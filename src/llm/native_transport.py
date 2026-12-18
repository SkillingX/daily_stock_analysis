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
from contextvars import ContextVar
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
    """流已向调用方交付有意义内容后中断；重试决策属于调用方适配层。

    结构化部分交付事实（#185 依赖，不需猜测）：

    - ``delivered_chars``：已交付给调用方的内容字符数；
    - ``delivered_tool_calls``：是否已交付过工具调用 delta（调用方不得重放）；
    - ``cause``：``"eof_without_terminal"``（干净 EOF 无终结帧）、
      ``"timeout"``（共享预算耗尽）或 ``"transport_error"``（底层传输异常）；
    - ``timeout_phase``：cause 为 timeout 时的预算窗口。

    信号独立于 attempt 捕获：即使本次调用没有关联审计 attempt（嵌套
    admitted 直通路径），只要交付过内容就照常抛出。

    ``failoverable`` 固定 False：已有意义的交付（文本或工具 delta）之后
    不存在"跨部署安全重试"的默认语义——工具 delta 绝不可被下游当作可
    重放。知道文本仅进了私有缓冲的普通适配层仍可有意识地走自己的恢复
    路径，但这是显式决策而非共享默认提示。
    """

    partial_delivery = True

    def __init__(
        self,
        message: str,
        *,
        delivered_chars: int,
        delivered_tool_calls: bool = False,
        cause: str = "transport_error",
        timeout_phase: str = "",
    ) -> None:
        super().__init__(message, failoverable=False)
        self.delivered_chars = delivered_chars
        self.delivered_tool_calls = delivered_tool_calls
        self.cause = cause
        self.timeout_phase = timeout_phase


class NativeStreamStopRequested(Exception):
    """请求级停止探针在流在途时触发（Web SSE 客户端断开等）。

    ``stream_stop = True``：调用方适配层以此终局整个调用，不进入任何
    部署/模型回退（断开的请求不再产生第二次物理出站）。流经
    ``_LimitedStream`` 既有收尾归还名额并落审计行；无 run 上下文的早关
    按既有 close 语义落截断终态。
    """

    stream_stop = True


# 请求级在途流停止探针：绑定方（问股 SSE 端点经适配器）在客户端断开时
# 置位共享标志；泵的取块轮询每片核对。ContextVar 只在绑定线程的调用上下文
# 内可见——普通报告/深研路径不绑定，行为不变。
_stream_stop_probe: ContextVar[Any] = ContextVar(
    "native_stream_stop_probe", default=None
)


def set_stream_stop_probe(check: Any) -> Any:
    """为调用方上下文绑定请求级在途流停止探针；返回 reset token。"""
    return _stream_stop_probe.set(check)


# ---------------------------------------------------------------------------
# 部署解析：从规范 model_list 判定原生可接管性。
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class NativeDeployment:
    """一个原生可接管的物理部署。

    凭据与可能携带凭据的字段（``api_base`` 的 query/userinfo、``api_key``/
    ``extra_headers``/``entry_params``）一律 ``repr=False``：诊断、日志或
    崩溃转储里的 dataclass 表示不暴露供应商密钥材料。
    """

    alias: str
    wire_model: str
    api_base: str = field(repr=False)
    api_key: str = field(repr=False)
    extra_headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    entry_params: Mapping[str, Any] = field(default_factory=dict, repr=False)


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


def native_kept_reason(model: str, model_list: Any | None) -> str:
    """`LLM_NATIVE_TRANSPORT=native` 下别名保持 LiteLLM 的明确原因。"""
    entries = [
        entry
        for entry in model_list or []
        if isinstance(entry, dict)
        and str(entry.get("model_name") or "").strip() == model
    ]
    if not entries:
        return "no matching model_list deployment (legacy/direct path keeps LiteLLM)"
    params = entries[0].get("litellm_params") or {}
    return native_block_reason(params) or "unknown"


def resolve_opted_in_native_plan(
    model: str,
    config: Any,
    *,
    labels_seen: set[str] | None = None,
) -> NativePlan | None:
    """启用原生传输时解析可接管的部署计划；保持 LiteLLM 时记录一次性标签。

    ``LLM_NATIVE_TRANSPORT=native`` 仅接管已验证形态（openai 兼容 + 显式
    api_base）的部署；其余渠道保持既有 LiteLLM 路径并给出一次明确原因
    标签。普通分析（#183）、Agent 工具回合与图像识股（#185）共用同一
    解析入口，避免各入口重复路由判定。
    """
    if getattr(config, "llm_native_transport", "") != "native":
        return None
    plan = resolve_native_plan(model, config.llm_model_list)
    if plan is not None:
        return plan
    reason = native_kept_reason(model, config.llm_model_list)
    if labels_seen is None or model not in labels_seen:
        if labels_seen is not None:
            labels_seen.add(model)
        logger.warning(
            "[NativeTransport] LLM_NATIVE_TRANSPORT=native but model %s keeps "
            "the LiteLLM path: %s",
            model,
            reason,
        )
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


def build_chat_completions_url(api_base: str) -> str:
    """把 Chat Completions 路径接在配置网关的路径上，保留其 query。

    网关把凭据放在 query（``https://gw/v1?key=...``）是已验证形态：请求
    URL 必须保持 path 与 query 各自的语义——路径接在 path 尾部，query
    原样保留，而不是把 ``/chat/completions`` 拼进 query 字符串。已显式
    含 completion 路径的 base（含尾部斜杠形态 ``/v1/chat/completions/``）
    判定前先归一尾部斜杠，不重复追加后缀。
    """
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(api_base.strip())
    path = (parts.path or "").rstrip("/")
    if not path.endswith("/chat/completions"):
        path += "/chat/completions"
    if not path.startswith("/"):
        path = "/" + path
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def build_chat_completions_request(
    deployment: NativeDeployment,
    call_kwargs: Mapping[str, Any],
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """返回 (url, headers, body)；headers 含凭据，调用方不得记录。

    最终 header 大小写不敏感合并：同名（任意大小写）配置头覆盖规范头，
    每个端点恰好一个有效 ``Authorization``。
    """
    url = build_chat_completions_url(deployment.api_base)
    final_headers: dict[str, str] = {}
    header_keys: dict[str, str] = {}

    def _set_header(name: str, value: str) -> None:
        lowered = name.lower()
        existing = header_keys.get(lowered)
        if existing is not None:
            final_headers[existing] = value
            return
        header_keys[lowered] = name
        final_headers[name] = value

    _set_header("Content-Type", "application/json")
    if deployment.api_key:
        _set_header("Authorization", f"Bearer {deployment.api_key}")
    for key, value in deployment.extra_headers.items():
        _set_header(str(key), str(value))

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
    return url, final_headers, body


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


def _current_run_stop() -> Exception | None:
    """Owning research run 已停止或请求级探针触发时返回可抛异常；否则 None。

    消费线程与请求线程同体（泵的轮询切片内联核对），不需要独立监视线程。
    无 run 上下文且无绑定探针（普通报告/渠道测试）恒为 None，行为不变。
    """
    from src.core.research_run import ResearchStopped, current_research

    run = current_research.get()
    if run is not None and run.stop_reason:
        return ResearchStopped(
            run.reason_text, stop_reason=run.stop_reason or "report_budget"
        )
    probe = _stream_stop_probe.get()
    if probe is not None and callable(probe) and probe():
        return NativeStreamStopRequested(
            "native stream stop requested by the owning request"
        )
    return None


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
# httpx 请求行日志脱敏：只覆盖本模块 client.send 期间，不改全局日志行为。
#
# httpx 在 ``client.send`` 内同步记录 INFO 请求行（含完整 URL）——网关把
# 凭据放 query/userinfo 时会落进服务日志。request-local ContextVar 在
# send 期间持有脱敏开关，logger filter 对该作用域内的 URL 类型参数
# 无条件去掉 query/userinfo：不依赖原文子串比对（normalized URL 会把
# 空格等编码成 %20，原文比对必漏）、不在请求前改写编码、无全局注册表，
# send 返回即失效；作用域外的 httpx 日志行为保持不变。
# ---------------------------------------------------------------------------

_REDACTED_QUERY_MARK = "<redacted-query>"
_native_send_redact: ContextVar[bool] = ContextVar(
    "native_transport_send_redact", default=False
)
_redact_filter_installed = False


def _redact_url_text(text: str) -> str:
    """去掉 URL 文本中的 query 与 userinfo，保留 scheme/host/port/path。"""
    parsed = urlparse(text)
    host = parsed.hostname or ""
    port = f":{parsed.port}" if parsed.port else ""
    base = f"{parsed.scheme or 'https'}://{host}{port}{parsed.path or ''}"
    return f"{base}?{_REDACTED_QUERY_MARK}" if parsed.query else base


def _is_http_url_text(text: str) -> bool:
    """字符串本身是否为 http(s) 绝对 URL（脱敏仅作用于 URL 形态的参数）。"""
    parsed = urlparse(text)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


class _SensitiveUrlLogFilter(logging.Filter):
    """重写 httpx 记录里本模块在途 send 的 URL 参数：无条件去 query/userinfo。

    只影响 native send 作用域内的记录；进程内其他 httpx 用途的日志行为
    保持不变（ContextVar 缺省 False，filter 直接放行）。httpx.URL 与
    http(s) 形态的字符串参数均无条件脱敏，不依赖原文子串比对。
    """

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        if not _native_send_redact.get():
            return True
        args = record.args
        if not args:
            return True
        new_args = list(args)
        for index, arg in enumerate(args):
            if isinstance(arg, httpx.URL):
                new_args[index] = _redact_url_text(str(arg))
            elif isinstance(arg, str) and _is_http_url_text(arg):
                new_args[index] = _redact_url_text(arg)
        record.args = tuple(new_args)
        return True


def _install_sensitive_url_filter() -> None:
    global _redact_filter_installed
    if _redact_filter_installed:
        return
    httpx_logger = logging.getLogger("httpx")
    if not any(isinstance(f, _SensitiveUrlLogFilter) for f in httpx_logger.filters):
        # 插到 filter 列表最前：litellm 在 import 时给 httpx logger 装了
        # SecretRedactionFilter，它会把 record.args 塌缩进 msg 并清空 args
        # ——排在其后时本模块在途 send 的 URL 已塌缩成整行字符串，脱敏
        # 失效。logger 级 filter 按列表顺序执行，必须先于它重写 URL 参数。
        httpx_logger.filters.insert(0, _SensitiveUrlLogFilter())
    _redact_filter_installed = True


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
    _install_sensitive_url_filter()
    logger.debug(
        "[NativeTransport] POST %s model=%s stream=%s",
        _safe_url_for_log(url),
        deployment.wire_model,
        bool(call_kwargs.get("stream")),
    )
    client = httpx.Client(timeout=_httpx_timeout(remaining))
    request = client.build_request("POST", url, json=body, headers=headers)
    try:
        # 请求行日志在 send 内同步记录：脱敏开关只需覆盖 send 作用域。
        redact_token = _native_send_redact.set(True)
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
        finally:
            _native_send_redact.reset(redact_token)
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

    def chunks(
        self, deadline: float | None, *, check_stop: bool = True
    ) -> Iterator[bytes]:
        """按绝对预算产出字节块；预算耗尽抛 :class:`NativeTimeoutError`。

        流消费（默认）在每次取块前核对停止事实——owning run 的停止或请求
        级探针。``chunks`` 的取块轮询本身就是有界切片（无块至多 0.5s 一醒），
        停止在同一轮询上及时中断，消费线程不需要第二条监视线程；
        ``_LimitedStream.__next__`` 既有分类随后落终态并归还名额。非流式
        响应体读取（``check_stop=False``）不在途中中断：#183 语义是已出站
        的完整响应返回后按取消事实记账，取消只阻止新工作。
        """
        while True:
            if check_stop:
                run_stop = _current_run_stop()
                if run_stop is not None:
                    raise run_stop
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
    """有界读取完整响应体；预算耗尽标记 attempt 超时后抛错。

    非流式响应体不在途中核对停止：#183 语义是已出站的完整响应返回后按
    取消事实记账（``cancelled_in_flight``），取消只阻止新工作。
    """
    from src.llm.attempt import STATUS_TIMEOUT

    chunks: list[bytes] = []
    try:
        for chunk in pump.chunks(deadline, check_stop=False):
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

    本类只做观测与传输生命周期，终结状态裁定集中在 ``_LimitedStream``
    （owning-run 取消 > 供应商截断 > 正常完成）：

    - 观测：usage 尾帧（顶层优先、choice 级兜底——当前 Kimi 形态）、
      finish_reason、交付事实（内容字符数与工具 delta）；
    - 及时采纳：provider 已报的用量（含显式零值）一经观测立即写入本次
      attempt，早关或后续失败都不丢；
    - 部分交付：已交付有意义内容（文本或工具 delta）后遭遇 abrupt
      EOF/超时/传输错误，抛 :class:`NativePartialDeliveryError`（结构化
      cause/phase/delivery 事实），独立于 attempt 捕获。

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
        self._delivered_tool_calls = False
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

    @property
    def terminal_seen(self) -> bool:
        """观测事实：是否见到终结帧（finish_reason 或 [DONE]）。

        供 ``_LimitedStream`` 裁定：自然耗尽但未见终结帧的流是未完成响应
        （即使零交付也不是 ok）。
        """
        return self._terminal_seen

    def __next__(self) -> dict[str, Any]:
        if self._exhausted:
            raise StopIteration
        try:
            return next(self._frame_iter)
        except StopIteration:
            self._exhausted = True
            self._finalize_stop(None)
            raise
        except BaseException as exc:
            # _finalize_stop 只在有交付事实时把原异常转换为结构化部分交付
            # 错误；无交付时原样返回，此处继续传播。
            self._finalize_stop(exc)
            raise

    # -- 内部 ------------------------------------------------------------

    def _produce_chunks(self) -> Iterator[dict[str, Any]]:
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
                elif self._exhausted:
                    # _handle_line 遇到 [DONE] 时置位：立即结束。
                    return
        # 干净 EOF 无终结帧的终结判定在 _finalize_stop 统一执行。

    def _finalize_stop(self, exc: BaseException | None) -> None:
        """统一流终结出口：采纳观测、释放传输、判定部分交付。

        独立于 attempt：即使本次调用没有关联审计 attempt（嵌套 admitted
        直通路径），已交付内容的 abrupt 终结同样上报结构化部分交付错误，
        调用方得以保留输出且永不重放已交付的工具调用或可见文本。
        """
        natural = exc is None and self._terminal_seen
        self._adopt_observed_usage(natural=natural)
        self._shutdown_transport()
        if natural:
            return
        if self._delivered_chars > 0 or self._delivered_tool_calls:
            if isinstance(exc, NativeTimeoutError):
                cause, phase = "timeout", exc.timeout_phase
            elif exc is None:
                cause, phase = "eof_without_terminal", ""
            else:
                cause, phase = "transport_error", ""
            raise NativePartialDeliveryError(
                "native stream interrupted after delivering "
                f"{self._delivered_chars} chars"
                + (" with tool deltas" if self._delivered_tool_calls else "")
                + f" ({cause})",
                delivered_chars=self._delivered_chars,
                delivered_tool_calls=self._delivered_tool_calls,
                cause=cause,
                timeout_phase=phase,
            ) from exc

    def _adopt_observed_usage(self, *, natural: bool) -> None:
        """及时采纳 provider 已报用量；仅在自然完成时判观测缺席。

        ``adopt_raw_stream_usage`` 自带首写守卫：流中已及时采纳后，终结
        调用不覆盖。异常终结不设 absent——错误响应体的用量仍可由既有
        失败路径采纳。
        """
        if self._attempt is None:
            return
        from src.llm.concurrency import adopt_raw_stream_usage

        if self._usage is not None:
            adopt_raw_stream_usage(self._attempt, self._usage, observed=True)
        elif natural:
            # include_usage 已请求且流完整耗尽而无 usage 帧：观测到的缺席。
            adopt_raw_stream_usage(self._attempt, None, observed=True)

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
        if not isinstance(raw_usage, Mapping):
            # 部分供应商把 usage 尾帧放在 choice 上（当前 Kimi 形态）；
            # 顶层保持优先，与 legacy raw 观察器同一规则。
            probe = frame.get("choices") or []
            candidate = (
                probe[0].get("usage")
                if probe and isinstance(probe[0], Mapping)
                else None
            )
            if isinstance(candidate, Mapping):
                raw_usage = candidate
        choices = frame.get("choices") or []
        chunk: dict[str, Any] = {
            "id": frame.get("id"),
            "object": frame.get("object") or "chat.completion.chunk",
            "created": frame.get("created") or 0,
            "model": frame.get("model") or self._wire_model,
            "choices": choices,
        }
        if isinstance(raw_usage, Mapping):
            # 只捕获，不在帧上采纳：终结清理（自然完成/早关/错误）统一采纳
            # 最后一次捕获的 payload，供应商分帧修正的总量不会被中间快照
            # 首写守卫锁死；chunk 仍携带原始 usage 供消费方可见。
            self._usage = dict(raw_usage)
            chunk["usage"] = dict(raw_usage)
        if choices and isinstance(choices[0], Mapping):
            finish = choices[0].get("finish_reason")
            if finish:
                self._finish = str(finish)
                self._terminal_seen = True
                # 观测事实先写 attempt：截断优先级由 _LimitedStream 裁定。
                if self._attempt is not None:
                    self._attempt.finish_reason = str(finish)
            delta = choices[0].get("delta")
            content = delta.get("content") if isinstance(delta, Mapping) else None
            if isinstance(content, str) and content:
                self._delivered_chars += len(content)
            tool_deltas = delta.get("tool_calls") if isinstance(delta, Mapping) else None
            if tool_deltas:
                self._delivered_tool_calls = True
        return chunk

    def _shutdown_transport(self) -> None:
        try:
            self._pump.stop()
        finally:
            self._client.close()

    def close(self) -> None:
        """早关：终结状态由外层 ``_LimitedStream`` 裁定；采纳观测并释放传输。"""
        self._exhausted = True
        self._adopt_observed_usage(natural=False)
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
