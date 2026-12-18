# -*- coding: utf-8 -*-
"""原生 HTTPX/SSE 模型传输边界（issue #183）。

为普通分析报告与渠道测试提供直接连接已配置网关的原生生成边界，供后续
工单（#182/#184/#185/#186）复用。范围刻意收窄：

- 仅接管 wire 前缀为 ``openai/`` 且显式配置 ``api_base`` 的部署——这是当前
  仓库已验证的渠道形态（YAML/Channels/网关的 OpenAI 兼容 Chat Completions）。
- 其他渠道（gemini/、anthropic/、vertex_ai/、deepseek/ 等原生 provider、
  缺少显式 api_base 的部署）保持既有 LiteLLM 路径，由 :func:`native_block_reason`
  给出明确原因标签。
- 复用现有 admission/名额（:mod:`src.llm.concurrency`）、逐请求审计
  （:mod:`src.llm.attempt`）与用量归一（:mod:`src.llm.usage`）机制；
  每个物理 HTTP 请求恰好一条审计事实，不新增第二套账本。
- LiteLLM 依赖与默认行为不变；``LLM_NATIVE_TRANSPORT=native`` 显式启用，
  默认/留空/``litellm`` 均走原 LiteLLM 路径，可随时回退。

交付边界语义（供 #185 复用，不需猜测）：
- 纯协议元数据帧（无内容 delta）后断流：允许调用方按剩余预算重试，
  边界经 ``remaining_timeout`` 暴露共享单调预算余量。
- 调用方已收到内容 delta 后断流：边界抛出带 ``delivered_chars`` 的
  :class:`NativePartialDeliveryError`，自身从不重试已交付的调用；
  工具等价的已交付事件同理（工具回合属 #185）。
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from queue import Empty, Full, Queue
from time import monotonic
from typing import Any, Iterator, Mapping
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

# LiteLLM 专属参数不外发；显式支持的字段见 _FORWARDED_CALL_KEYS。
_FORWARDED_CALL_KEYS = (
    "max_tokens",
    "temperature",
    "top_p",
    "stop",
    "n",
    "seed",
    "presence_penalty",
    "frequency_penalty",
    "tools",
    "tool_choice",
    "response_format",
    "user",
    "parallel_tool_calls",
    "logit_bias",
)

# 与上游参考一致的 fail-fast 状态码：确定性请求/配置错误跨部署重试无意义。
_NO_FAILOVER_STATUSES = frozenset({400, 404, 413, 422})

_CONNECT_READ_CAP_SECONDS = 10.0
_WRITE_CAP_SECONDS = 30.0


# ---------------------------------------------------------------------------
# 错误族：类名嵌入既有 classify_call_error 的标记（Timeout/RateLimit/Authentication）。
# ---------------------------------------------------------------------------


class NativeTransportError(Exception):
    """原生传输错误基类；``failoverable`` 表示跨部署重试是否有意义。"""

    def __init__(self, message: str, *, failoverable: bool = True) -> None:
        super().__init__(message)
        self.failoverable = failoverable


class NativeTimeoutError(NativeTransportError, TimeoutError):
    """连接/读取或共享调用预算超时。"""

    def __init__(
        self,
        message: str,
        *,
        failoverable: bool = True,
        timeout_phase: str = "",
    ) -> None:
        super().__init__(message, failoverable=failoverable)
        self.timeout_phase = timeout_phase


class NativeHTTPError(NativeTransportError):
    """携带 HTTP 状态与响应体（供既有错误体用量提取复用）的状态错误。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        body: Any = None,
        failoverable: bool = True,
    ) -> None:
        super().__init__(message, failoverable=failoverable)
        self.status_code = status_code
        self.body = body


class NativeAuthenticationError(NativeHTTPError):
    """鉴权被拒（401/403 中代表凭据无效的语义子集由调用方区分）。"""


class NativeRateLimitError(NativeHTTPError):
    """限流（429）。"""


class NativeHTTPStatusError(NativeHTTPError):
    """其他非 200 HTTP 状态。"""


class NativeProviderError(NativeTransportError):
    """非 HTTP 状态的供应商/网络错误（连接失败、非 JSON 响应体等）。"""


class NativePartialDeliveryError(NativeProviderError):
    """流已向调用方交付内容后断流；重试决策属于调用方适配层。

    ``delivered_chars`` 是已交付给调用方的内容字符数（结构化部分交付事实）。
    """

    def __init__(self, message: str, *, delivered_chars: int) -> None:
        super().__init__(message, failoverable=True)
        self.delivered_chars = delivered_chars


# ---------------------------------------------------------------------------
# 部署解析：从规范 model_list 判定原生可接管性。
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NativeDeployment:
    """一个原生可接管的物理部署。``api_key`` 永不入日志。"""

    alias: str
    wire_model: str
    api_base: str
    api_key: str
    extra_headers: Mapping[str, str] = field(default_factory=dict)
    entry_params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class NativePlan:
    """一个别名下的全部原生部署，按配置顺序作为备用次序。"""

    alias: str
    deployments: tuple[NativeDeployment, ...]


def native_block_reason(entry_params: Mapping[str, Any]) -> str | None:
    """None 表示该部署可原生接管；否则返回明确的保持 LiteLLM 原因。"""
    wire_model = str(entry_params.get("model") or "").strip()
    api_base = str(entry_params.get("api_base") or "").strip()
    if not wire_model:
        return "deployment has no wire model"
    if not wire_model.startswith("openai/"):
        prefix = wire_model.split("/", 1)[0]
        return (
            f"wire prefix '{prefix}/' is outside the verified native scope "
            f"(OpenAI-compatible chat with explicit api_base); keeping LiteLLM"
        )
    if not api_base:
        return (
            "openai-compatible deployment has no explicit api_base; "
            "keeping LiteLLM (no invented provider defaults)"
        )
    return None


def _strip_openai_prefix(wire_model: str) -> str:
    """剥掉最多一层 openai/ 前缀；组织命名空间（如 Qwen/...）原样保留。"""
    if wire_model.startswith("openai/"):
        return wire_model[len("openai/") :]
    return wire_model


def resolve_native_plan(
    model: str,
    model_list: Any | None,
) -> NativePlan | None:
    """解析别名对应的原生部署计划；任一部署不可接管则整个别名保持 LiteLLM。"""
    from src.llm.generation_params import _resolve_litellm_model_list_entries

    normalized_model = (model or "").strip()
    if not normalized_model or not model_list:
        return None
    entries = _resolve_litellm_model_list_entries(normalized_model, model_list)
    if not entries:
        return None
    deployments: list[NativeDeployment] = []
    for entry in entries:
        params = entry.get("litellm_params")
        if not isinstance(params, Mapping):
            params = {}
        reason = native_block_reason(params)
        if reason is not None:
            logger.warning(
                "[NativeTransport] model %s deployment is not native-capable: %s",
                normalized_model,
                reason,
            )
            return None
        alias = str(entry.get("model_name") or normalized_model).strip()
        headers_raw = params.get("extra_headers")
        deployments.append(
            NativeDeployment(
                alias=alias,
                wire_model=_strip_openai_prefix(str(params.get("model") or "").strip()),
                api_base=str(params.get("api_base") or "").strip(),
                api_key=str(params.get("api_key") or ""),
                extra_headers=dict(headers_raw) if isinstance(headers_raw, Mapping) else {},
                entry_params=dict(params),
            )
        )
    return NativePlan(alias=normalized_model, deployments=tuple(deployments))


def native_draft_block_reason(*, model: str, base_url: str) -> str | None:
    """渠道测试草稿的原生接管判定（无 model_list，直接看协议形态）。"""
    wire_model = (model or "").strip()
    if not wire_model:
        return "draft model is empty"
    if not wire_model.startswith("openai/"):
        prefix = wire_model.split("/", 1)[0]
        return (
            f"resolved model prefix '{prefix}/' is outside the verified native "
            "scope (OpenAI-compatible chat); keeping LiteLLM"
        )
    if not (base_url or "").strip():
        return "draft has no base_url; native transport requires an explicit endpoint"
    return None


def build_draft_native_deployment(
    *,
    model: str,
    base_url: str,
    api_key: str,
    extra_headers: Mapping[str, str] | None = None,
) -> NativeDeployment:
    """渠道测试草稿的原生部署。"""
    return NativeDeployment(
        alias=model.strip(),
        wire_model=_strip_openai_prefix(model.strip()),
        api_base=base_url.strip(),
        api_key=api_key,
        extra_headers=dict(extra_headers or {}),
        entry_params={},
    )


# ---------------------------------------------------------------------------
# 请求构造：与 Router 对 openai 兼容部署的实际语义一致。
# ---------------------------------------------------------------------------


def build_chat_completions_request(
    deployment: NativeDeployment,
    call_kwargs: Mapping[str, Any],
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """返回 (url, headers, body)；headers 含凭据，调用方不得记录。"""
    base = deployment.api_base.rstrip("/")
    url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if deployment.api_key:
        headers["Authorization"] = f"Bearer {deployment.api_key}"
    for key, value in deployment.extra_headers.items():
        headers[str(key)] = str(value)

    body: dict[str, Any] = {
        "model": deployment.wire_model,
        "messages": call_kwargs.get("messages") or [],
    }
    for key in _FORWARDED_CALL_KEYS:
        if call_kwargs.get(key) is not None:
            body[key] = call_kwargs[key]
    if call_kwargs.get("stream"):
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}

    entry = deployment.entry_params
    entry_extra_body = entry.get("extra_body")
    call_extra_body = call_kwargs.get("extra_body")
    merged_extra: dict[str, Any] = {}
    if isinstance(entry_extra_body, Mapping):
        merged_extra.update(entry_extra_body)
    if isinstance(call_extra_body, Mapping):
        merged_extra.update(call_extra_body)
    body.update(merged_extra)

    effort = entry.get("reasoning_effort")
    if effort and (
        "allowed_openai_params" not in entry
        or "reasoning_effort" in (entry.get("allowed_openai_params") or [])
    ):
        body["reasoning_effort"] = effort
    return url, headers, body


def _httpx_timeout(remaining: float | None) -> httpx.Timeout | None:
    """read 保留全部剩余预算；connect/pool 快速失败上限，write 30s 上限。"""
    if remaining is None:
        return None
    capped = max(remaining, 0.05)
    return httpx.Timeout(
        connect=min(_CONNECT_READ_CAP_SECONDS, capped),
        read=capped,
        write=min(_WRITE_CAP_SECONDS, capped),
        pool=min(_CONNECT_READ_CAP_SECONDS, capped),
    )


def _current_attempt() -> Any:
    from src.llm.attempt import current_attempt

    return current_attempt.get()


def _mark_attempt_outbound(attempt: Any) -> None:
    if attempt is None:
        return
    attempt.outbound = True
    attempt.transport_observed = True


def _safe_url_for_log(url: str) -> str:
    """仅记录 scheme+host+path；query/userinfo 可能携带凭据，一律不落日志。"""
    parsed = urlparse(url)
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    return f"{parsed.scheme or 'https'}://{host}{port}{parsed.path}"


# ---------------------------------------------------------------------------
# 一次物理请求（非流式 JSON 或 SSE 流），作为 limited_completion 的调用目标。
# ---------------------------------------------------------------------------


def native_completion(deployment: NativeDeployment, **call_kwargs: Any) -> Any:
    """发送一次物理 HTTP 请求；流式返回可迭代 SSE 块（dict 形状）。"""
    timeout = call_kwargs.get("timeout")
    remaining = (
        float(timeout)
        if isinstance(timeout, (int, float)) and float(timeout) > 0
        else None
    )
    deadline = monotonic() + remaining if remaining is not None else None
    attempt = _current_attempt()
    if attempt is not None:
        attempt.wire_model = deployment.wire_model
    url, headers, body = build_chat_completions_request(deployment, call_kwargs)
    logger.debug(
        "[NativeTransport] POST %s model=%s stream=%s",
        _safe_url_for_log(url),
        deployment.wire_model,
        bool(call_kwargs.get("stream")),
    )
    client = httpx.Client(timeout=_httpx_timeout(remaining))
    request = client.build_request("POST", url, json=body, headers=headers)
    try:
        try:
            response = client.send(request, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            # 连接未建立：请求未出进程，不记出站事实。
            if attempt is not None:
                attempt.transport_observed = True
            if isinstance(exc, (httpx.ConnectTimeout, httpx.PoolTimeout)):
                _note_attempt_timeout_phase(attempt, "first_response")
                raise NativeTimeoutError(
                    f"native transport connect failed: {type(exc).__name__}",
                    failoverable=True,
                    timeout_phase="first_response",
                ) from exc
            raise NativeProviderError(
                f"native transport connection failed: {type(exc).__name__}"
            ) from exc
        except httpx.HTTPError as exc:
            # 请求已写出（读等待/写中失败）：记出站事实。
            _mark_attempt_outbound(attempt)
            if isinstance(exc, httpx.TimeoutException):
                _note_attempt_timeout_phase(attempt, "first_response")
                raise NativeTimeoutError(
                    f"native transport read timeout: {type(exc).__name__}",
                    failoverable=True,
                    timeout_phase="first_response",
                ) from exc
            raise NativeProviderError(
                f"native transport request failed: {type(exc).__name__}"
            ) from exc
    except BaseException:
        client.close()
        raise

    _mark_attempt_outbound(attempt)
    pump = _PumpedByteStream(response)
    if response.status_code != 200:
        try:
            error_body_text = _read_body_bounded(pump, deadline, attempt)
        finally:
            pump.stop()
            client.close()
        parsed = _parse_json_object(error_body_text)
        error_cls: type[NativeHTTPError]
        if response.status_code == 401:
            error_cls = NativeAuthenticationError
        elif response.status_code == 429:
            error_cls = NativeRateLimitError
        else:
            error_cls = NativeHTTPStatusError
        raise error_cls(
            f"native transport HTTP {response.status_code}",
            status_code=response.status_code,
            body=parsed,
            failoverable=response.status_code not in _NO_FAILOVER_STATUSES,
        )

    if call_kwargs.get("stream"):
        return NativeStreamIterator(
            pump=pump,
            client=client,
            attempt=attempt,
            deadline=deadline,
            wire_model=deployment.wire_model,
        )

    try:
        payload_text = _read_body_bounded(pump, deadline, attempt)
    finally:
        pump.stop()
        client.close()
    payload = _parse_json_object(payload_text)
    if payload is None:
        raise NativeProviderError(
            "native transport returned a non-JSON body",
            failoverable=True,
        )
    _adopt_non_stream_response(attempt, payload)
    return payload


def _note_attempt_timeout_phase(attempt: Any, phase: str) -> None:
    if attempt is not None and not getattr(attempt, "timeout_phase", ""):
        attempt.timeout_phase = phase


class _PumpedByteStream:
    """后台线程泵响应字节，消费侧按共享单调预算限时取块。

    ``iter_lines``/阻塞读会被未完成的 SSE 行或断续的字节间隔困住：泵线程
    只负责搬运字节（受 httpx 每次读超时约束），绝对预算由消费侧
    ``chunks(deadline)`` 在每次取块时强制执行——未完成行的滴流、近截止
    帧之后的间隔都同样受限。与 ``_consume_litellm_stream`` 的 pump+queue
    先例同构。
    """

    def __init__(self, response: httpx.Response) -> None:
        self._response = response
        self._queue: Queue[Any] = Queue(maxsize=512)
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._pump, daemon=True, name="native-transport-pump"
        )
        self._thread.start()

    def _offer(self, item: Any) -> None:
        while not self._stop.is_set():
            try:
                self._queue.put(item, timeout=0.05)
                return
            except Full:
                continue

    def _pump(self) -> None:
        try:
            for chunk in self._response.iter_bytes():
                if self._stop.is_set():
                    break
                self._offer(("bytes", chunk))
            self._offer(("eof", None))
        except BaseException as exc:  # noqa: BLE001 - 错误类型由消费侧分类
            self._offer(("error", exc))
        finally:
            try:
                self._response.close()
            except Exception:  # noqa: BLE001 - 清理失败不掩盖原始结果
                pass

    def chunks(self, deadline: float | None) -> Iterator[bytes]:
        """按绝对预算产出字节块；预算耗尽抛 :class:`NativeTimeoutError`。"""
        while True:
            wait: float | None
            if deadline is not None:
                wait = deadline - monotonic()
                if wait <= 0:
                    raise NativeTimeoutError(
                        "native transport budget exhausted while bytes were "
                        "still arriving",
                        failoverable=True,
                        timeout_phase="response_total",
                    )
            else:
                wait = 0.25
            try:
                kind, payload = self._queue.get(timeout=min(wait, 0.5) if deadline is not None else wait)
            except Empty:
                continue
            if kind == "eof":
                return
            if kind == "error":
                raise payload
            yield payload

    def stop(self) -> None:
        self._stop.set()
        try:
            self._response.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响名额释放
            pass
        self._thread.join(timeout=0.5)


def _read_body_bounded(
    pump: _PumpedByteStream, deadline: float | None, attempt: Any
) -> str:
    """有界读取完整响应体；预算耗尽标记 attempt 超时后抛错。"""
    from src.llm.attempt import STATUS_TIMEOUT

    chunks: list[bytes] = []
    try:
        for chunk in pump.chunks(deadline):
            chunks.append(chunk)
    except NativeTimeoutError:
        if attempt is not None and attempt.status == "in_flight":
            attempt.status = STATUS_TIMEOUT
            attempt.timeout_phase = "response_total"
        raise
    return b"".join(chunks).decode("utf-8", errors="replace")


def _parse_json_object(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if not stripped or stripped[:1] in {"<", "["}:
        return None
    try:
        parsed = json.loads(stripped)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _adopt_non_stream_response(attempt: Any, payload: Mapping[str, Any]) -> None:
    """非流式回执：显式 usage 键区分提供方明确零值与缺报；终结/截断语义。

    审计行持久化仍由 ``limited_completion`` 既有所有者执行（每个物理请求
    恰好一行），这里只把提供方原始 presence 写进本次 attempt。
    """
    if attempt is None:
        return
    from src.llm.usage import sanitized_provider_usage

    raw_usage = payload.get("usage")
    if isinstance(raw_usage, Mapping):
        attempt.usage_presence = "provided"
        attempt.usage_provided = sanitized_provider_usage(raw_usage)
    else:
        attempt.usage_presence = "absent"
        attempt.usage_provided = {}
    choices = payload.get("choices") or []
    if choices:
        finish = choices[0].get("finish_reason") if isinstance(choices[0], Mapping) else None
        attempt.finish_reason = finish or None
        if finish in {"length", "content_filter"} and attempt.status == "in_flight":
            attempt.status = "truncated"


# ---------------------------------------------------------------------------
# SSE 流迭代：dict 块 + 结构化部分交付 + 共享单调预算。
# ---------------------------------------------------------------------------


class NativeStreamIterator:
    """消费 openai 兼容 SSE 流；由 ``_LimitedStream`` 包裹并持有名额。

    字节经 :class:`_PumpedByteStream` 泵入，绝对共享预算在每次取块时执行，
    不依赖逐行返回（未完成行的滴流同样受限）。
    """

    def __init__(
        self,
        *,
        pump: _PumpedByteStream,
        client: httpx.Client,
        attempt: Any,
        deadline: float | None,
        wire_model: str,
    ) -> None:
        self._pump = pump
        self._client = client
        self._attempt = attempt
        self._deadline = deadline
        self._wire_model = wire_model
        self._delivered_chars = 0
        self._usage: dict[str, Any] | None = None
        self._finish: str | None = None
        self._terminal_seen = False
        self._exhausted = False
        self._line_buffer = b""
        self._frame_iter = self._produce_chunks()

    def __iter__(self) -> NativeStreamIterator:
        return self

    @property
    def remaining_timeout(self) -> float | None:
        """共享调用预算余量（秒）；调用方按剩余预算回退（无预算时为 0）。"""
        if self._deadline is None:
            return None
        return max(self._deadline - monotonic(), 0.0)

    def __next__(self) -> dict[str, Any]:
        if self._exhausted:
            raise StopIteration
        try:
            return next(self._frame_iter)
        except StopIteration:
            self._exhausted = True
            self._finalize_natural_end()
            raise
        except BaseException as exc:
            self._finalize_error(exc)
            raise

    # -- 内部 ------------------------------------------------------------

    def _produce_chunks(self) -> Iterator[dict[str, Any]]:
        try:
            for raw in self._pump.chunks(self._deadline):
                self._line_buffer += raw
                while True:
                    newline = self._line_buffer.find(b"\n")
                    if newline < 0:
                        break
                    line = self._line_buffer[:newline].decode(
                        "utf-8", errors="replace"
                    )
                    self._line_buffer = self._line_buffer[newline + 1 :]
                    chunk = self._handle_line(line)
                    if chunk is not None:
                        yield chunk
                    elif chunk is None and self._exhausted:
                        # _handle_line 遇到 [DONE] 时置位：立即结束。
                        return
            # 供应商干净关闭但未见终结帧：按截断处理（部分结果语义）。
        except NativeTimeoutError:
            self._mark_timeout("response_total")
            raise
        except BaseException as exc:  # noqa: BLE001
            if self._delivered_chars > 0:
                raise NativePartialDeliveryError(
                    "native stream dropped after delivering "
                    f"{self._delivered_chars} chars: {type(exc).__name__}",
                    delivered_chars=self._delivered_chars,
                ) from exc
            raise

    def _mark_timeout(self, phase: str) -> None:
        from src.llm.attempt import STATUS_TIMEOUT

        if self._attempt is not None and self._attempt.status == "in_flight":
            self._attempt.status = STATUS_TIMEOUT
            self._attempt.timeout_phase = phase

    def _handle_line(self, line: str) -> dict[str, Any] | None:
        stripped = line.strip().lstrip("\ufeff")
        if not stripped or stripped.startswith(":"):
            return None
        if not stripped.startswith("data:"):
            return None
        payload = stripped[len("data:") :].strip()
        if payload == "[DONE]":
            self._terminal_seen = True
            self._exhausted = True
            return None
        frame = _parse_json_object(payload)
        if frame is None:
            return None
        return self._chunk_from_frame(frame)

    def _chunk_from_frame(self, frame: dict[str, Any]) -> dict[str, Any] | None:
        raw_usage = frame.get("usage")
        if isinstance(raw_usage, Mapping):
            self._usage = dict(raw_usage)
        choices = frame.get("choices") or []
        chunk: dict[str, Any] = {
            "id": frame.get("id"),
            "object": frame.get("object") or "chat.completion.chunk",
            "model": frame.get("model") or self._wire_model,
            "choices": choices,
        }
        if isinstance(raw_usage, Mapping):
            chunk["usage"] = dict(raw_usage)
        if choices and isinstance(choices[0], Mapping):
            finish = choices[0].get("finish_reason")
            if finish:
                self._finish = str(finish)
                self._terminal_seen = True
            delta = choices[0].get("delta")
            content = delta.get("content") if isinstance(delta, Mapping) else None
            if isinstance(content, str) and content:
                self._delivered_chars += len(content)
        return chunk

    def _mark_truncated(self) -> None:
        from src.llm.attempt import STATUS_TRUNCATED

        if self._attempt is not None and self._attempt.status == "in_flight":
            self._attempt.status = STATUS_TRUNCATED

    def _finalize_natural_end(self) -> None:
        """流自然耗尽（[DONE] 或干净 EOF）：采纳用量并落终结状态。

        干净 EOF 但未见终结帧（finish_reason/[DONE] 都没到）时，已交付内容
        的流按结构化部分交付错误上报（调用方不得静默当作完成）；未交付内容
        的流保持静默耗尽，由消费方按"零块"语义处理。
        """
        from src.llm.concurrency import adopt_raw_stream_usage
        from src.llm.attempt import STATUS_OK

        if self._attempt is None:
            self._shutdown_transport()
            return
        adopt_raw_stream_usage(self._attempt, self._usage, observed=True)
        partial_without_terminal = (
            not self._terminal_seen and self._delivered_chars > 0
        )
        if self._attempt.status == "in_flight":
            if self._terminal_seen:
                self._attempt.status = STATUS_OK
                self._attempt.finish_reason = self._finish
            else:
                self._mark_truncated()
        self._shutdown_transport()
        if partial_without_terminal:
            raise NativePartialDeliveryError(
                "native stream ended without a terminal frame after delivering "
                f"{self._delivered_chars} chars",
                delivered_chars=self._delivered_chars,
            )

    def _finalize_error(self, exc: BaseException) -> None:
        from src.llm.attempt import (
            STATUS_CANCELLED_IN_FLIGHT,
            classify_call_error,
        )

        if self._attempt is None:
            self._shutdown_transport()
            return
        if not isinstance(exc, NativeTimeoutError) and self._attempt.status == "in_flight":
            if self._captured_run_stop():
                self._attempt.status = STATUS_CANCELLED_IN_FLIGHT
            elif self._delivered_chars > 0:
                self._mark_truncated()
            else:
                self._attempt.status = classify_call_error(exc, stopped=False)
        self._shutdown_transport()

    def _captured_run_stop(self) -> bool:
        from src.core.research_run import current_research

        run = current_research.get()
        return bool(run is not None and run.stop_reason)

    def _shutdown_transport(self) -> None:
        try:
            self._pump.stop()
        finally:
            self._client.close()

    def close(self) -> None:
        """早关：状态由外层 ``_LimitedStream`` 裁定，这里只负责释放传输。"""
        self._exhausted = True
        self._shutdown_transport()


# ---------------------------------------------------------------------------
# 部署循环：各次尝试共享本次调用的单调预算。
# ---------------------------------------------------------------------------


def dispatch_native_plan(plan: NativePlan, call_kwargs: dict[str, Any]) -> Any:
    """按配置次序尝试部署；每个物理请求一个审计事实，预算跨尝试共享。"""
    timeout = call_kwargs.get("timeout")
    deadline = (
        monotonic() + float(timeout)
        if isinstance(timeout, (int, float)) and float(timeout) > 0
        else None
    )
    last_error: NativeTransportError | None = None
    for index, deployment in enumerate(plan.deployments):
        attempt_kwargs = dict(call_kwargs)
        if deadline is not None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise NativeTimeoutError(
                    "shared call budget exhausted before backup deployment "
                    f"{index + 1}/{len(plan.deployments)}; no request sent",
                    failoverable=False,
                    timeout_phase="call_budget",
                )
            attempt_kwargs["timeout"] = remaining
        from functools import partial

        from src.llm.concurrency import limited_completion

        try:
            return limited_completion(
                partial(native_completion, deployment), **attempt_kwargs
            )
        except NativeTransportError as exc:
            if not exc.failoverable:
                raise
            last_error = exc
    raise last_error if last_error is not None else NativeProviderError(
        "native plan has no deployments"
    )
