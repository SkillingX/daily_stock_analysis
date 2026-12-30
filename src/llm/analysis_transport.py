"""One upstream HTTP execution per local admission.

Upstream owns the protocol. We observe raw usage before normalization and
retain the existing send fence, read deadlines, audit and delivery semantics.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Iterator, Mapping
from functools import partial
from time import monotonic
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from src.config import Config

import httpx

from src.core.research_run import ResearchStopped
from src.llm import native_engine, native_transport as local, native_types as types
from src.llm.concurrency import limited_completion
from src.llm.generation_params import (
    GenerationParamRecovery,
    apply_litellm_param_recovery,
    get_cached_litellm_generation_param_recovery,
    remember_litellm_generation_param_recovery,
)
from src.llm.native_resolve import ALLOWED_REQUEST_DEFAULT_KEYS, resolve_deployment
from src.llm.openai_transport import iter_openai_stream_chunks, parse_chat_completion_stream_chunk, parse_openai_response
from src.llm.sse import SSEStreamState, iter_sse_events, iter_sse_json_events
from src.llm.transport import _prepare_protocol_request
from src.llm.upstream_errors import classify_litellm_generation_param_error
from src.llm.usage import raw_chat_usage, sanitized_provider_usage


def _resolve(d: local.NativeDeployment) -> types.DeploymentSpec:
    """Require upstream resolution to preserve the authorized route and credentials."""
    target = local.build_chat_completions_url(d.api_base)
    params = dict(d.entry_params)
    # Only extra_headers was authorized by the local configuration loader.
    if any(params.get(key) for key in ("headers", "default_headers", "azure_ad_token", "client", "base_url")):
        raise local.NativeProviderError("Conflicting route settings", failoverable=False)
    extra = params.get("extra_body") or {}
    if not isinstance(extra, Mapping) or {"model", "stream", "messages"}.intersection(extra):
        raise local.NativeProviderError("Invalid deployment body override", failoverable=False)
    # Explicit keyless YAML gateways are supported. Never substitute a legacy key.
    if any(
        k.lower() in {"authorization", "x-api-key"} and not str(v or "").strip() for k, v in d.extra_headers.items()
    ):
        raise local.NativeProviderError("Empty credential header", failoverable=False)
    params["_dsa_disable_env_expansion"] = True
    allowed = params.pop("allowed_openai_params", None)
    if allowed is not None:
        if not isinstance(allowed, list) or any(
            not isinstance(key, str) or key not in ALLOWED_REQUEST_DEFAULT_KEYS for key in allowed
        ):
            raise local.NativeProviderError("Invalid allowed_openai_params", failoverable=False)
        if "reasoning_effort" not in allowed:
            params.pop("reasoning_effort", None)
    params.update(
        model="openai/" + d.wire_model, api_base=d.api_base, api_key=d.api_key, extra_headers=dict(d.extra_headers)
    )
    entry = resolve_deployment(params["model"], alias=d.alias, params=params)
    if (
        isinstance(entry, types.Unsupported)
        or entry.protocol != "openai_chat"
        or entry.endpoint_url != target
        or entry.wire_model != d.wire_model
        or entry.api_key != d.api_key
    ):
        raise local.NativeProviderError("Invalid analysis deployment", failoverable=False)
    return entry


def resolve_analysis_deployments(plan: local.NativePlan) -> list[types.DeploymentSpec]:
    """Use the identical preflight for CLI validation and ordinary analysis."""
    return [_resolve(d) for d in plan.deployments]


def analysis_plan_ready(plan: local.NativePlan | None) -> bool:
    """Preflight the entire alias without sending a request or exposing credentials."""
    if not plan:
        return False
    try:
        return bool(resolve_analysis_deployments(plan))
    except (local.NativeTransportError, ValueError):
        return False


def _research_entry(config: Config) -> types.DeploymentSpec:
    """Use one explicit deployment. Never inherit routing, recovery or request overrides."""
    invalid = ValueError("Invalid DEEP_RESEARCH_LITELLM_CONFIG deployment")
    deployments = config.research_deployments
    if not deployments or len(deployments) != 1:
        raise invalid
    item = deployments[0]
    if set(item) != {"model_name", "litellm_params"}:
        raise invalid
    params = item["litellm_params"]
    if set(params) - {"model", "api_base", "api_key", "api_surface", "reasoning_effort", "store"}:
        raise invalid
    effort = params.get("reasoning_effort", "medium")
    if (params.get("api_surface") != "responses" or effort not in ("medium", "high")
            or params.get("store", False) is not False):
        raise invalid
    alias, model, base, key = item["model_name"], params.get("model"), params.get("api_base"), params.get("api_key")
    for value in (alias, model, base, key):
        if (not isinstance(value, str) or not value or not value.isascii() or not value.isprintable()
                or " " in value or value.startswith(("os.environ/", "$"))):
            raise invalid
    if not model.startswith("openai/") or not all(model.split("/")) or any(c in model for c in "$?#{}"):
        raise invalid
    try:
        url = urlsplit(base)
        path = url.path.rstrip("/")
        if (url.scheme not in ("http", "https") or not url.hostname or url.port == 0 or url.username is not None
                or any(c in base for c in "%?#\\") or "//" in url.path
                or set(path.lower().split("/")) & {".", "..", "chat", "messages", "completions"}
                or "/responses" in path.removesuffix("/responses").lower()
                or httpx.URL(base).path.rstrip("/") != path):
            raise invalid
        entry = resolve_deployment(model, alias=alias, params={
            **params, "reasoning_effort": effort, "_dsa_disable_env_expansion": True,
        })
    except (httpx.InvalidURL, ValueError, types.NativeAPIError):
        raise invalid from None
    if (isinstance(entry, types.Unsupported) or entry.protocol != "openai_responses"
            or entry.api_key != key or entry.wire_model != model.removeprefix("openai/")
            or entry.endpoint_url != base.rstrip("/").removesuffix("/responses") + "/responses"):
        raise invalid
    return entry


def preflight_research_text(config: Config) -> str:
    """Exercise the same request builder offline. Return only the effective effort."""
    entry = _research_entry(config)
    body = _prepare(entry, [{"role": "user", "content": "probe"}], True, {"max_output_tokens": 1})[2]
    return str(body["reasoning"]["effort"])


def _research_stream(
    config: Config, entry: types.DeploymentSpec, messages: list[dict[str, Any]], max_output_tokens: int,
    *, tools: list[dict[str, Any]] | None = None, timeout: float | None = None,
    observe: Callable[[dict[str, Any], str], None] | None = None,
) -> Any:
    """Admit one Responses round with the caller's remaining budget."""
    if type(max_output_tokens) is not int or max_output_tokens <= 0:
        raise ValueError("Expected a positive output budget")
    limit = config.llm_stream_response_timeout
    return limited_completion(
        partial(_send, entry), model=entry.alias, messages=messages, tools=tools,
        max_output_tokens=max_output_tokens, stream=True, timeout=limit if timeout is None else min(limit, timeout),
        _native_stream_windows=(config.llm_stream_first_chunk_timeout, config.llm_stream_idle_chunk_timeout),
        _observe_response=observe, _agent_call_budget=timeout is not None and timeout < limit,
    )


def generate_research_text(config: Config, prompt: str, *, max_output_tokens: int) -> str:
    """Generate text in one admitted stream without global candidates or parameter retries."""
    from src.llm.attempt import ENTRY_NARRATE, attempt_scope_if_unbound

    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Expected research text")
    entry = _research_entry(config)
    with attempt_scope_if_unbound(ENTRY_NARRATE, "research_text"):
        stream = _research_stream(config, entry, [{"role": "user", "content": prompt}], max_output_tokens)
        try:
            parts: list[str] = []
            for chunk in stream:
                parts.append(local.extract_stream_text(chunk))
                if stream.finish_reason and (stream.finish_reason != "stop" or not any(p.strip() for p in parts)):
                    if stream.delivered_chars or stream.delivered_tool_calls:
                        raise local.NativePartialDeliveryError(
                            "Incomplete research text", delivered_chars=stream.delivered_chars,
                            delivered_tool_calls=stream.delivered_tool_calls, cause="invalid_payload",
                        )
                    raise local.NativeStreamIncompleteError("Empty research text", failoverable=False)
            return "".join(parts)
        finally:
            stream.close()


def _prepare(
    entry: types.DeploymentSpec, messages: list[dict[str, Any]], stream: bool, kwargs: Mapping[str, Any]
) -> types.PreparedRequest:
    # Keep the pinned deployment policy (including YAML defaults) in one place.
    data = dict(kwargs, _dsa_disable_env_expansion=True)
    if stream and entry.protocol == "openai_chat":
        data.setdefault("stream_options", {"include_usage": True})
    prepared = _prepare_protocol_request(entry, messages, stream, data)
    if entry.protocol == "openai_responses":
        body = prepared[2]
        allowed = [tool["function"] for tool in kwargs.get("tools") or []]
        if (body.get("reasoning") != {"effort": entry.request_defaults.get("reasoning_effort")}
                or body.get("stream") is not True or body.get("store") is not False
                or body.get("max_output_tokens") != kwargs["max_output_tokens"]
                or body.get("model") != entry.wire_model or not body.get("input")
                or (body.get("tools") or []) != [dict(fn, type="function") for fn in allowed]
                or body.keys() - {"model", "input", "stream", "store", "max_output_tokens", "reasoning",
                                  "include", "tools", "instructions"}):
            raise ValueError("Invalid Responses request")
    if not stream:
        # Existing non-streaming clients (including vision) omit the flag entirely.
        prepared[2].pop("stream", None)
    return prepared


class _AnalysisPump(local._ResponsePump):
    """Run one admitted upstream request and capture usage before normalization."""

    def __init__(
        self, entry: types.DeploymentSpec, kwargs: dict[str, Any],
        deadline: float | None, first: float | None,
    ) -> None:
        self.entry = entry
        self.observe = kwargs.pop("_observe_response", None)
        self.kwargs = kwargs
        self.status = 0
        self.effort_echo = "missing"
        client = httpx.Client(event_hooks={"request": [self._trace], "response": [self._received]})
        super().__init__(client, self._pump, deadline, first)

    def _trace(self, request: httpx.Request) -> None:
        request.extensions["trace"] = self._trace_send_milestone

    def _received(self, response: httpx.Response) -> None:
        self.status = response.status_code
        self._response = response

    def _parse(
        self, entry: types.DeploymentSpec, raw: Mapping[str, Any], secrets: Iterable[str]
    ) -> types.NativeCompletionResponse:
        self.latest = raw_chat_usage(raw)
        # In-band failures reach the audit writer through the exception body.
        payload = {**raw, "usage": self.latest if raw.get("error") else None}
        local._raise_if_quota(200, payload)
        try:
            return parse_openai_response(entry, payload, secrets)
        except (TypeError, ValueError, OverflowError):
            # Conversion errors may echo the provider's raw field in logs.
            raise local.NativeProviderError("Invalid non-stream response field", failoverable=False) from None

    def _observe_response(self, event: dict[str, Any], name: str) -> None:
        """Keep raw counters by field, preferring top-level values within one event."""
        response = event.get("response")
        for source in (response, event):
            if isinstance(source, Mapping) and isinstance(source.get("usage"), dict):
                snapshot = dict(self.latest or {})
                for key, value in sanitized_provider_usage(source["usage"]).items():
                    if isinstance(value, dict):
                        value = {**snapshot.get(key, {}), **value}
                    snapshot[key] = value
                self.latest = snapshot
        kind = event.get("type") or name
        # Keep conflicts sticky across lifecycle events. Drain through the terminal
        # receipt before rejecting the turn, so its usage is still auditable.
        reasoning = response.get("reasoning") if isinstance(response, Mapping) else None
        effort = reasoning.get("effort") if isinstance(reasoning, Mapping) else None
        if effort is not None and self.effort_echo != "mismatch":
            self.effort_echo = "matched" if effort == self.entry.request_defaults["reasoning_effort"] else "mismatch"
        if self._attempt is not None:
            self._attempt.effort_echo = self.effort_echo
        if kind == "response.completed" and self.effort_echo == "mismatch":
            raise local.NativeProviderError("Responses reasoning effort mismatch", failoverable=False)
        if self.observe is not None:
            self.observe(event, kind)
        if kind == "response.output_text.delta" and not isinstance(event.get("delta"), str):
            raise local.NativeProviderError("Invalid Responses text delta", failoverable=False)
        if kind == "response.completed" and isinstance(response, Mapping) and (
            response.get("status") not in (None, "completed", "incomplete") or response.get("error")
        ):
            raise local.NativeProviderError("Conflicting Responses terminal", failoverable=False)

    def _frames(
        self, entry: types.DeploymentSpec, parts: Iterable[bytes], secrets: Iterable[str], cancel: Callable[[], None]
    ) -> Iterator[types.NativeStreamChunk]:
        """Capture reported usage and reject malformed tool delivery before normalization."""
        if entry.protocol == "openai_responses":
            # Upstream normalizes totals and discards usage on failure. Observe each
            # event before handing it back to the unmodified protocol decoder.
            def observed_events() -> Iterator[bytes]:
                """Preserve the provider's data lines and stop observing at the decoder's terminal."""
                for frame in iter_sse_events(parts, cancel_check=cancel):
                    raw = frame.data.strip()
                    if raw and raw != "[DONE]":
                        try:
                            event = json.loads(raw)
                        except ValueError:
                            raise local.NativeProviderError("Invalid Responses event", failoverable=False) from None
                        if isinstance(event, dict):
                            self._observe_response(event, frame.event)
                    data = frame.data.replace("\n", "\ndata: ")
                    yield f"event: {frame.event}\ndata: {data}\n\n".encode()

            yield from iter_openai_stream_chunks(entry, observed_events(), secrets, cancel)
            return
        state = SSEStreamState()
        for _, raw in iter_sse_json_events(
            parts, state=state, provider=entry.provider, secrets=secrets, cancel_check=cancel
        ):
            observed = raw_chat_usage(raw)
            if observed is not None:
                self.latest = observed
            # The upstream parser fills missing indices and coerces them to int.
            # A malformed fragment is already delivery, even on the first frame.
            has_tools = False
            for choice in raw.get("choices") or []:
                delta = choice.get("delta") if isinstance(choice, Mapping) else None
                fragments = delta.get("tool_calls") if isinstance(delta, Mapping) else None
                if fragments is None:
                    continue
                has_tools |= bool(fragments)
                if not isinstance(fragments, list) or any(
                    not isinstance(part, Mapping)
                    or type(part.get("index")) is not int
                    or part["index"] < 0
                    or part.get("type") not in (None, "function")
                    or (part.get("function") is not None and not isinstance(part["function"], Mapping))
                    for part in fragments
                ):
                    raise local.NativePartialDeliveryError(
                        "Invalid tool fragment", delivered_chars=0,
                        delivered_tool_calls=True, cause="invalid_payload",
                    )
            try:
                local._raise_if_quota(200, raw)
                # Usage is accounted from provider fields only. Avoid synthesized totals.
                packet = parse_chat_completion_stream_chunk(
                    {**raw, "usage": None}, default_model=entry.wire_model, provider=entry.provider, secrets=secrets
                )
            except Exception as exc:
                # A parser error must not erase delivery in this very frame.
                delivered = len(local.extract_stream_text(raw))
                if not delivered and not has_tools:
                    raise
                raise local.NativePartialDeliveryError(
                    "Invalid stream frame after delivery", delivered_chars=delivered,
                    delivered_tool_calls=has_tools, cause="invalid_payload",
                ) from exc
            if packet is not None:
                yield packet
        self.done = state.saw_done

    def _execute(self) -> None:
        args: dict[str, Any] = dict(
            candidates=[self.entry],
            pool=None,
            using_pool=False,
            messages=self.kwargs.pop("messages", []),
            kwargs=self.kwargs,
            num_retries=0,
            prepare_request_fn=_prepare,
            http_client=self._client,
        )
        if not self.kwargs.get("stream"):
            obj = native_engine.execute_pooled_completion(**args, parse_response_fn=self._parse).model_dump()
            obj["usage"] = self.latest
            self._offer(("headers", obj))
            return
        stream = native_engine.stream_pooled_completion(**args, iter_stream_fn=self._frames)
        self._offer(("headers", None))
        try:
            for packet in stream:
                if self._stop.is_set():
                    return
                self._offer(
                    (
                        "chunk",
                        {
                            "choices": [ch.model_dump() for ch in packet.choices],
                            "model": packet.model,
                            "usage": self.latest,
                        },
                    )
                )
            self._offer(("eof", None))
        finally:
            stream.close()

    def _pump(self) -> None:
        token = local._native_send_redact.set(True)
        try:
            try:
                self._execute()
            except types.NativeAPIError as exc:
                body = exc.body if isinstance(exc.body, dict) else None
                if body and (usage := raw_chat_usage(body)) is not None:
                    body = {**body, "usage": usage}
                responses = self.entry.protocol == "openai_responses"
                if responses and isinstance(exc, types.NativeRateLimitError):
                    raise local.NativeRateLimitError("Responses rate limited", status_code=self.status, body=body) from exc
                local._raise_if_quota(self.status, body)
                if responses and (isinstance(exc, types.NativeAuthenticationError)
                                  or exc.error_code == "model_access_denied"):
                    raise local.NativeAuthenticationError(
                        "Responses authorization denied", status_code=self.status, body=body, failoverable=False,
                    ) from exc
                # A reader timeout after HTTP 200 still belongs to the active deadline.
                if responses and self.status == 200 and not isinstance(exc, types.NativeTimeoutError):
                    raise local.NativeStreamIncompleteError("Responses stream failed", body=body) from exc
                if self.status == 200 and exc.error_code == "non_sse_json_response":
                    # The engine consumed the response without delivering any delta.
                    raise local.NativeStreamIncompleteError("Expected SSE, received JSON", body=body) from exc
                if isinstance(exc, types.NativeTimeoutError):
                    raise local.NativeTimeoutError("Model timeout", timeout_phase="response_total") from exc
                cls = local.NativeAuthenticationError if self.status == 401 else local.NativeHTTPStatusError
                raise cls(
                    f"Model request failed (HTTP {self.status})",
                    status_code=self.status,
                    body=body,
                    failoverable=self.status not in local._NO_FAILOVER_STATUSES,
                ) from exc
        except BaseException as exc:
            self._offer(("error", exc))
        finally:
            local._native_send_redact.reset(token)


def _send(entry: types.DeploymentSpec, **kwargs: Any) -> Any:
    """Hand streams to the caller and adopt non-stream usage before attempt finalization."""
    windows = kwargs.pop("_native_stream_windows", None)
    attempt = local._current_attempt()
    if attempt is not None:
        attempt.wire_model = entry.wire_model
        if entry.protocol == "openai_responses":
            attempt.effort_echo = "missing"
    local._install_sensitive_url_filter()
    deadline = monotonic() + kwargs["timeout"] if kwargs.get("timeout") else None
    first = monotonic() + windows[0] if windows else None
    pump = _AnalysisPump(entry, kwargs, deadline, first)
    handed_off = False
    try:
        response = pump.wait_for_headers(
            deadline,
            check_stop=bool(kwargs.get("stream")),
            window=(lambda: (first, "first_response")) if windows else None,
        )
        if kwargs.get("stream"):
            stream = local.NativeStreamIterator(
                pump=pump,
                client=pump._client,
                attempt=attempt,
                deadline=deadline,
                wire_model=entry.wire_model,
                first_frame_deadline=first,
                idle_chunk_timeout=windows[1] if windows else None,
            )
            handed_off = True
            return stream
        assert response is not None
        local._adopt_non_stream_response(attempt, response)
        return response
    except Exception:
        # Parsing can fail after _parse captured usage. Keep the original error
        # and let limited_completion persist this attempt exactly once.
        if not kwargs.get("stream") and pump.latest is not None:
            local._adopt_non_stream_response(attempt, {"usage": pump.latest})
        raise
    finally:
        if not handed_off:
            pump.stop()
            pump._client.close()


def _deployment_id(entry: types.DeploymentSpec, params: Mapping[str, Any]) -> str:
    # No credentials or signed URLs in the cache key. Separate JSON and SSE.
    identity = json.dumps(
        [
            *([entry.alias] if entry.protocol == "openai_responses" else []),
            entry.wire_model,
            entry.endpoint_url,
            entry.api_key,
            entry.extra_headers,
            bool(params.get("stream")),
            entry.extra_body,
            entry.request_defaults,
            params.get("extra_body"),
        ],
        sort_keys=True,
    )
    return hashlib.sha256(identity.encode()).hexdigest()


def dispatch_analysis(
    plan: local.NativePlan,
    kwargs: dict[str, Any],
    *,
    stream_windows: tuple[float, float] | None = None,
    stream_consumer: Callable[[Any], Any] | None = None,
    after_validation: list[Callable[[], None]] | None = None,
    messages_for_deployment: Callable[[str], list[dict[str, Any]]] | None = None,
) -> Any:
    """Validate the whole alias before the first request. Learn only on complete consumption."""
    entries = resolve_analysis_deployments(plan)
    deadline = monotonic() + kwargs["timeout"] if kwargs.get("timeout") else None
    pending: tuple[str, dict[str, Any], GenerationParamRecovery, Any] | None = None

    def send(index: int, params: dict[str, Any]) -> Any:
        nonlocal pending
        pending = None
        entry = entries[index]
        model = entry.wire_model
        scope = {"deployment_id": _deployment_id(entry, params)}
        if messages_for_deployment is not None:
            params["messages"] = messages_for_deployment(scope["deployment_id"])
        cached = get_cached_litellm_generation_param_recovery(model, request_overrides=scope)
        if cached:
            params = apply_litellm_param_recovery(params, cached)
        call = partial(_send, entry)
        try:
            return limited_completion(call, **params)
        except local.NativeHTTPStatusError as error:
            if error.status_code not in (400, 422):
                raise
            fix = classify_litellm_generation_param_error(error)
            if fix is None and params.get("stream") and isinstance(error.body, Mapping):
                # Gateways can name the nested field alone. Keep rejection rules upstream.
                detail = str(error.body.get("error", "")).lower()
                if "include_usage" in detail:
                    fix = classify_litellm_generation_param_error(
                        ValueError(detail.replace("include_usage", "stream_options"))
                    )
            if fix is None:
                raise
            updated = apply_litellm_param_recovery(params, fix)

            def payload(options: dict[str, Any]) -> dict[str, Any]:
                return _prepare(entry, options.get("messages", []), bool(options.get("stream")), options)[2]

            if updated == params or payload(updated) == payload(params):
                raise
            if deadline is not None:
                left = deadline - monotonic()
                if left <= 0:
                    raise
                updated["timeout"] = left
            result = limited_completion(call, **updated)
            pending = (model, scope, fix, result)
            return result

    def consume(stream: Any) -> Any:
        assert stream_consumer is not None
        try:
            return stream_consumer(stream)
        except (local.NativePartialDeliveryError, ResearchStopped):
            raise
        except Exception as exc:
            if stream.delivered_chars or stream.delivered_tool_calls:
                raise local.NativePartialDeliveryError(
                    "Analysis stream rejected after delivery",
                    delivered_chars=stream.delivered_chars,
                    delivered_tool_calls=stream.delivered_tool_calls,
                    cause="invalid_payload",
                ) from exc
            raise

    result = local.dispatch_native_plan(
        plan, kwargs, stream_windows=stream_windows, stream_consumer=consume if stream_consumer else None, send=send
    )
    if pending:
        model, scope, fix, reply = pending
        if kwargs.get("stream"):
            complete = stream_consumer is not None and reply.consumed and reply.finish_reason == "stop"
        else:
            choices = reply.get("choices") or []
            complete = bool(
                choices
                and choices[0].get("finish_reason") == "stop"
                and (choices[0].get("message") or {}).get("content")
            )
        if complete and not local._current_run_stop():
            learn = partial(remember_litellm_generation_param_recovery, model, fix, request_overrides=scope)
            if after_validation is None:
                learn()
            else:
                after_validation.append(learn)
    return result
