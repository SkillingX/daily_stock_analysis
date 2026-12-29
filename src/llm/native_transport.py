# -*- coding: utf-8 -*-
"""原生 HTTPX/SSE 模型传输边界（issue #183）。

仅对显式配置端点的 OpenAI 兼容 Chat Completions 发送请求。
别名下所有部署必须可解析，逐次物理出站复用现有限额和用量审计。
"""

from __future__ import annotations

import json
import logging
import socket
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from queue import Empty, Full, Queue
from time import monotonic
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Iterator, Mapping, NoReturn, cast
from urllib.parse import urlparse

import httpx

if TYPE_CHECKING:  # 避免运行期配置导入环；from __future__ annotations 下仅注解用
    from src.config import Config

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
# body 逐读传输上限相对消费者窗口的有界松弛：传输层 socket 读无法被中途
# 打断，松弛保证消费者精确窗口（首帧/闲时/overall）恒先到期，传输上限
# 只在消费侧停摆时兜底。
_BODY_READ_SLACK_SECONDS = 0.5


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

    recovery_handled: bool = False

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
    """HTTP 429 或供应商显式报告的额度、速率限制。"""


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
      ``"timeout"``（共享预算耗尽）、``"transport_error"``（底层传输异常）、
      ``"done_without_finish"``（[DONE] 到达但无供应商 finish 帧）或
      ``"invalid_payload"``（流终结后聚合/校验失败）——后两者由 Agent
      适配层在已交付有意义内容而终态不可重放时构造；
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


class NativeStreamIncompleteError(NativeProviderError):
    """纯元数据流干净结束：零交付（无文本、无工具 delta）且无终结帧。

    与 :class:`NativePartialDeliveryError` 互斥：本类只描述零交付——失败
    部署的元数据帧不构成任何可重放内容，``failoverable=True``，经
    :func:`dispatch_native_plan` 的流消费边界交还部署推进（同别名下一
    部署优先）。部署机会用尽后的回退裁定属于调用方：普通分析保持既有
    预算内同模型非流式安全回退；Agent 保持既有终结证据失败终局。
    """

    def __init__(self, message: str, *, failoverable: bool = True) -> None:
        super().__init__(message, failoverable=failoverable)
        # 消费阶段事实：该错误由流消费边界产生（区别于预流出站失败），
        # 调用方据此裁定部署机会用尽后的安全回退路径。
        self.stream_phase = "consumed"


class NativeStreamStopRequested(Exception):
    """请求级停止探针在流在途时触发（Web SSE 客户端断开等）。

    ``stream_stop = True``：调用方适配层以此终局整个调用，不进入任何
    部署/模型回退（断开的请求不再产生第二次物理出站）。流经
    ``_LimitedStream`` 既有收尾归还名额并落审计行：出站已建立但尚未交付
    有意义文本/工具 delta 时落 ``cancelled_in_flight``（出站前保持
    ``stopped_pre_outbound``）；已有有意义交付后保持部分交付截断终态、
    零重放。run 级停止保持取消优先。
    """

    stream_stop = True


class _SendFencedAfterStop(Exception):
    """写前栅栏：owning 泵停止后拦截迟到的请求字节写出。

    仅由泵线程 send 路径的 trace 回调（``send_request_headers.started``）
    在停止态抛出，用于在 header 字节写出前中止 send 并退出泵线程；
    停止后的错误不再被消费（``_offer`` 在停止态直接丢弃），异常类型本身
    不参与任何归类。
    """


# 请求级在途流停止探针：绑定方（问股 SSE 端点经适配器）在客户端断开时
# 置位共享标志；泵的取块轮询每片核对。ContextVar 只在绑定线程的调用上下文
# 内可见——普通报告/深研路径不绑定，行为不变。
_stream_stop_probe: ContextVar[Any] = ContextVar(
    "native_stream_stop_probe", default=None
)


@contextmanager
def stream_stop_probe_scope(check: Callable[[], bool] | None) -> Iterator[None]:
    """把请求级停止探针绑定到本调用上下文，退出时恢复（typed、scoped）。

    原生请求共用此绑定边界：准入排队的轮询切片与传输收尾的
    停止核对读同一探针——排队等待期间断开的请求同样零出站及时终局。
    未绑定探针（普通报告/渠道测试）行为完全不变。
    """
    if check is None:
        yield
        return
    token = _stream_stop_probe.set(check)
    try:
        yield
    finally:
        _stream_stop_probe.reset(token)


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
    """None 表示该部署可原生接管；否则返回明确的拒绝请求 原因。"""
    wire_model = str(entry_params.get("model") or "").strip()
    api_base = str(entry_params.get("api_base") or "").strip()
    if not wire_model or wire_model == "openai/":
        return "deployment has no wire model"
    if not wire_model.startswith("openai/"):
        prefix = wire_model.split("/", 1)[0]
        return (
            f"wire prefix '{prefix}/' is outside the verified native scope "
            f"(OpenAI-compatible chat with explicit api_base); configure an OpenAI-compatible deployment with api_base"
        )
    if not api_base:
        return (
            "openai-compatible deployment has no explicit api_base; "
            "configure an OpenAI-compatible deployment with api_base (no invented provider defaults)"
        )
    try:
        build_chat_completions_url(api_base)
    except ValueError:
        return "invalid api_base; provide an absolute HTTP(S) URL"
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
    """解析别名对应的原生部署计划；任一部署不可接管则整个别名拒绝请求。"""
    from src.llm.generation_params import _resolve_litellm_model_list_entries

    normalized_model = (model or "").strip()
    if not normalized_model or not model_list:
        return None
    entries = _resolve_litellm_model_list_entries(normalized_model, model_list)
    if not entries and normalized_model.startswith("openai/"):
        # Legacy keys share the configured OpenAI endpoint and wire model.
        entries = [
            {"model_name": normalized_model,
             "litellm_params": {**item["litellm_params"], "model": normalized_model}}
            for item in model_list if item.get("model_name") == "__legacy_openai__"
        ]
    if not entries:
        return None
    deployments: list[NativeDeployment] = []
    for entry in entries:
        params = entry.get("litellm_params")
        if not isinstance(params, Mapping):
            params = {}
        if entry.get("missing_api_key_reference"):
            logger.warning("[NativeTransport] Missing configured API key reference for %s", normalized_model)
            return None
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
    return native_block_reason({"model": model, "api_base": base_url})


def native_kept_reason(model: str, model_list: Any | None) -> str:
    """`LLM_NATIVE_TRANSPORT=native` 下别名拒绝请求 的明确原因。"""
    entries = [
        entry
        for entry in model_list or []
        if isinstance(entry, dict)
        and str(entry.get("model_name") or "").strip() == model
    ]
    if not entries:
        return "no matching model_list deployment"
    params = entries[0].get("litellm_params") or {}
    return native_block_reason(params) or "unknown"


def resolve_opted_in_native_plan(
    model: str,
    config: Any,
    *,
    labels_seen: set[str] | None = None,
) -> NativePlan | None:
    """Resolve configured deployments without guessing a provider endpoint."""
    model_list = config.llm_model_list
    from src.llm.generation_params import _resolve_litellm_model_list_entries

    # A dedicated vision/agent model may use its own legacy endpoint alongside YAML.
    # Never replace a declared but invalid alias or borrow its credentials.
    if (
        model.startswith("openai/")
        and getattr(config, "openai_api_keys", None)
        and getattr(config, "openai_base_url", None)
        and not _resolve_litellm_model_list_entries(model, model_list)
    ):
        from src.config import Config

        model_list = Config._legacy_keys_to_model_list(
            [], [], config.openai_api_keys, config.openai_base_url, []
        )
    plan = resolve_native_plan(model, model_list)
    if plan is not None:
        return plan
    reason = native_kept_reason(model, model_list)
    if labels_seen is None or model not in labels_seen:
        if labels_seen is not None:
            labels_seen.add(model)
        logger.warning(
            "[NativeTransport] LLM_NATIVE_TRANSPORT=native but model %s has no "
            "supported deployment: %s",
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
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.port == 0:
        raise ValueError("Native deployment requires an absolute HTTP(S) api_base")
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


def _httpx_timeout(
    remaining: float | None, *, read_cap: float | None = None
) -> httpx.Timeout | None:
    """read 保留全部剩余预算（可被更紧的阶段窗口覆盖）；connect/pool 快速
    失败上限，write 30s 上限。"""
    effective = remaining
    if read_cap is not None and (effective is None or read_cap < effective):
        effective = read_cap
    if effective is None:
        return None
    capped = max(effective, 0.05)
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
    """发送一次物理 HTTP 请求；流式返回可迭代 SSE 块（dict 形状）。

    物理 send 统一在 owning 泵线程内执行，header 等待由消费侧绝对单调
    截止约束（滴灌的半截 header 无法重置总体预算）。

    ``_native_stream_windows``（私有注入，随 ``dispatch_native_plan`` 的
    ``stream_windows`` 进入，不落出站请求体）：Agent 语义的两个阶段窗口
    ``(首帧窗口, 闲时窗口)``。header 等待与首个 SSE 帧共享首帧窗口（与
    legacy ``_streamed_completion`` 的 header+首帧同窗一致），其后每次读
    间隔受闲时窗口约束；两窗都从本次物理出站的单调时钟派生，overall 共享
    预算仍由调用方 ``timeout`` 派生。未注入时（普通 #183 分析/渠道测试）
    header 等待与响应体读取同受共享调用预算约束，阶段归属
    ``response_total``。
    """
    windows = call_kwargs.pop("_native_stream_windows", None)
    first_timeout: float | None = None
    idle_timeout: float | None = None
    if windows is not None:
        first_timeout = max(float(windows[0]), 0.001)
        idle_timeout = max(float(windows[1]), 0.001)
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
    send_started = monotonic()
    read_cap: float | None = None
    # header 阶段超时归属：普通路径（无注入窗口）没有比共享预算更紧的
    # 阶段窗口，header 等待与响应体同受总体预算——绝对截止与传输层超时
    # 统一归 response_total；Agent 窗口路径按首帧窗口归属（overall 更紧
    # 时仍归 response_total）。
    header_phase = "response_total"
    if first_timeout is not None:
        read_cap = first_timeout
        header_phase = "first_response"
        if remaining is not None and remaining <= first_timeout:
            read_cap = remaining
            header_phase = "response_total"
    body_cap: float | None = None
    if call_kwargs.get("stream") and first_timeout is not None:
        # body 逐读的传输上限放宽到两个消费者窗口之上（精确窗口由
        # NativeStreamIterator 的绝对截止执行，永不早于消费者窗口触发）。
        body_cap = max(first_timeout, idle_timeout or 0.0) + _BODY_READ_SLACK_SECONDS
        if remaining is not None:
            body_cap = min(body_cap, remaining)
    client = httpx.Client(timeout=_httpx_timeout(remaining, read_cap=read_cap))
    request = client.build_request("POST", url, json=body, headers=headers)
    first_frame_deadline = (
        send_started + first_timeout if first_timeout is not None else None
    )

    # 所有物理请求共用同一 owning 泵：send 在泵线程内执行，header 等待由
    # 消费侧的绝对单调截止约束——httpx read 是不活动超时，逐字节滴灌的
    # 半截 header 会不断重置它，只有绝对截止能终结请求（Agent 按配置的
    # send→header→首帧一窗，普通路径按共享调用预算）。到期先 stop
    # （shutdown 唤醒阻塞的 header 读、物理关闭完成后）才释放名额/进入
    # 回退，无并发遗留 attempt。
    # header 等待的停止核对策略随流式与否显式声明：流式（Agent 与普通
    # 分析共用）在每次轮询切片核对停止事实，send 在途的请求零出站及时
    # 终局；非流式不核对——已 admitted 的调用跨 header/body 边界一致地
    # 跑完并按取消事实记账（与 ``_read_body_bounded`` 的
    # ``check_stop=False`` 同一语义，取消只阻止新工作）。
    pump = _PumpedByteStream(client=client, request=request, body_read_cap=body_cap)
    header_window = (
        (lambda: (first_frame_deadline, "first_response"))
        if first_timeout is not None
        else None
    )
    try:
        response = pump.wait_for_headers(
            deadline,
            check_stop=bool(call_kwargs.get("stream")),
            window=header_window,
        )
    except httpx.HTTPError as exc:
        pump.stop()
        client.close()
        _raise_for_send_failure(exc, attempt, header_phase)
    except BaseException:
        if pump.headers_sent:
            # header 字节已完整写出后等到期的停止/截止是已出站事实；
            # 连接未完成或请求未写出不算出站（取消排队/无连接不计）。
            _mark_attempt_outbound(attempt)
        pump.stop()
        client.close()
        raise

    _mark_attempt_outbound(attempt)
    if response.status_code != 200:
        try:
            error_body_text = _read_body_bounded(pump, deadline, attempt)
        finally:
            pump.stop()
            client.close()
        parsed = _parse_json_object(error_body_text)
        _raise_if_quota(response.status_code, parsed)
        error_cls: type[NativeHTTPError]
        if response.status_code == 401:
            error_cls = NativeAuthenticationError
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
            first_frame_deadline=(
                send_started + first_timeout if first_timeout is not None else None
            ),
            idle_chunk_timeout=idle_timeout,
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
    _raise_if_quota(200, payload)
    _adopt_non_stream_response(attempt, payload)
    return payload


def _raise_for_send_failure(
    exc: BaseException,
    attempt: Any,
    header_phase: str,
) -> NoReturn:
    """send 阶段失败的既有归类：connect 族不记出站，其余记出站。

    同步 send 与泵线程 send 的失败事件共用同一映射（connect 未出进程只
    记 transport_observed；读写失败记出站事实；超时按 header 阶段归属），
    恒以结构化传输错误抛出。
    """
    if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
        # 连接未建立：请求未出进程，不记出站事实。
        if attempt is not None:
            attempt.transport_observed = True
        if isinstance(exc, (httpx.ConnectTimeout, httpx.PoolTimeout)):
            _note_attempt_timeout_phase(attempt, header_phase)
            raise NativeTimeoutError(
                f"native transport connect failed: {type(exc).__name__}",
                failoverable=True,
                timeout_phase=header_phase,
            ) from exc
        raise NativeProviderError(
            f"native transport connection failed: {type(exc).__name__}"
        ) from exc
    # 请求已写出（读等待/写中失败）：记出站事实。
    _mark_attempt_outbound(attempt)
    if isinstance(exc, httpx.TimeoutException):
        _note_attempt_timeout_phase(attempt, header_phase)
        raise NativeTimeoutError(
            f"native transport read timeout: {type(exc).__name__}",
            failoverable=True,
            timeout_phase=header_phase,
        ) from exc
    raise NativeProviderError(
        f"native transport request failed: {type(exc).__name__}"
    ) from exc


def _note_attempt_timeout_phase(attempt: Any, phase: str) -> None:
    if attempt is not None and not getattr(attempt, "timeout_phase", ""):
        attempt.timeout_phase = phase


def _effective_window_phase(
    deadline: float | None, window: Callable[[], tuple[float | None, str]]
) -> str:
    """传输层超时归属当前生效阶段；overall 先到期时归 ``response_total``。

    泵的 socket 读不可中途打断，可能晚于消费者窗口触发：按触发时刻与
    ``chunks`` 相同的更紧者规则取阶段，不凭窗口切换历史猜。
    """
    phase = "response_total"
    if deadline is not None and deadline - monotonic() <= 0:
        return phase
    window_deadline, window_phase = window()
    if window_deadline is not None and (
        deadline is None or window_deadline < deadline
    ):
        phase = window_phase
    return phase


def _unblock_response_reader(response: httpx.Response) -> None:
    """先 shutdown 原始 socket 再关 fd：唤醒阻塞在读取上的泵线程。

    ``Response.close()`` 只关 fd，不会打断另一线程里已阻塞的 ``recv``
    （macOS/BSD 下读会一直停到 socket 读超时）：泵线程随后在
    ``stop()`` 的 ``join`` 上白等，早关/超时收尾变慢甚至在线程池外滞留。
    经 httpcore 响应扩展 ``network_stream`` 取原始 socket 先
    ``shutdown(SHUT_RDWR)`` 立即唤醒阻塞读（httpx 0.27.0/httpcore 1.0.2
    与 0.29.0/httpcore 1.0.9 环回实证均为毫秒级退出）；流已自然结束或
    socket 已关闭时 shutdown 幂等失败，静默放过。随后 ``close()`` 照常
    释放连接与池引用。
    """
    stream = response.extensions.get("network_stream")
    get_extra = getattr(stream, "get_extra_info", None)
    if get_extra is None:
        return
    try:
        sock = get_extra("socket")
    except Exception:  # noqa: BLE001 - 扩展信息缺失不阻塞收尾
        return
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


class _PumpedByteStream:
    """后台线程泵响应字节，消费侧按共享单调预算限时取块。

    ``iter_lines``/阻塞读会被未完成的 SSE 行或断续的字节间隔困住：泵线程
    负责物理 send 与字节搬运（受 httpx 每次读超时约束），绝对预算由消费
    侧 ``wait_for_headers``/``chunks(deadline)`` 在每次取块时强制执行——
    滴灌的半截 header、未完成行的滴流、近截止帧之后的间隔都同样受限。
    与 ``_consume_litellm_stream`` 的 pump+queue 先例同构。

    ``send`` 在泵线程内执行：header 等待与首帧的绝对截止由消费侧
    ``wait_for_headers`` 强制执行——httpx read 是不活动超时，逐字节滴灌
    的半截 header 会不断重置它，只有消费者侧的绝对单调截止能按配置窗口
    （Agent）或共享调用预算（普通路径）终结请求。到期先 ``stop()``
    （shutdown 唤醒阻塞读）再抛错，物理关闭完成后才释放名额/进入回退，
    无并发遗留 attempt。
    """

    def __init__(
        self,
        *,
        client: httpx.Client,
        request: httpx.Request | None,
        body_read_cap: float | None = None,
    ) -> None:
        self._response: httpx.Response | None = None
        self._client = client
        self._request = request
        self._body_read_cap = body_read_cap
        self._wire_stream: Any = None
        self._headers_sent = False
        self._attempt = _current_attempt()
        # 物理发里程碑（httpx 文档化的 trace 扩展）：header 字节完整
        # 写出→出站事实；TCP/TLS 完成→可 shutdown 的底层流（header
        # 等待期收尾用）。回调只记录事实，不落任何日志/请求内容
        # （请求可能携带凭据）。
        if request is not None:
            request.extensions["trace"] = self._trace_send_milestone
        self._queue: Queue[Any] = Queue(maxsize=512)
        self._stop = threading.Event()
        self._joined = False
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

    def _trace_send_milestone(self, name: str, info: Any) -> None:
        """记录 send 里程碑事实（不落日志）：header 已写出 / 连接已完成。"""
        if name.endswith(".send_request_headers.started"):
            # 写前栅栏（httpx 官方 trace 契约的 header 写开始事件）：
            # owning 泵已停止后，迟到完成的连接不得再写出任何请求字节；
            # 连接已建立则先 shutdown，随后异常中止 send、退出泵线程。
            if self._stop.is_set():
                self._shutdown_wire_stream()
                raise _SendFencedAfterStop()
        elif name.endswith(".send_request_headers.complete"):
            self._headers_sent = True
            # A cancellation snapshot can be published before response headers arrive.
            _mark_attempt_outbound(self._attempt)
        elif name.endswith(".connect_tcp.complete") or name.endswith(
            ".start_tls.complete"
        ):
            # 官方 trace 契约：完成事件的流对象在 info["return_value"]。
            self._wire_stream = info.get("return_value")
            if self._stop.is_set():
                # stop 之后才完成的连接：立即 shutdown，不留悬挂传输；
                # 后续写请求也会被写前栅栏拦截。
                self._shutdown_wire_stream()

    @property
    def headers_sent(self) -> bool:
        """物理请求字节已完整写出（``send_request_headers.complete``）。"""
        return self._headers_sent

    def _pump(self) -> None:
        try:
            # send 在泵线程内执行：headers 事件先入队，随后线程内把
            # body 逐读上限放宽（必须发生在首次 body 读之前——
            # httpcore 在 body 读生成器首次迭代时读取该值）。请求行
            # 日志在 send 内同步记录：脱敏开关须覆盖本线程的 send
            # 作用域（新线程不继承调用方 context）。
            redact_token = _native_send_redact.set(True)
            try:
                assert self._request is not None
                self._response = self._client.send(self._request, stream=True)
            finally:
                _native_send_redact.reset(redact_token)
            if self._body_read_cap is not None:
                timeout_extension = self._request.extensions.get("timeout")
                if isinstance(timeout_extension, dict):
                    timeout_extension["read"] = self._body_read_cap
            self._offer(("headers", self._response))
            for chunk in self._response.iter_bytes():
                if self._stop.is_set():
                    break
                self._offer(("bytes", chunk))
            self._offer(("eof", None))
        except BaseException as exc:  # noqa: BLE001 - 错误类型由消费侧分类
            self._offer(("error", exc))
        finally:
            try:
                if self._response is not None:
                    self._response.close()
            except Exception:  # noqa: BLE001 - 清理失败不掩盖原始结果
                pass

    def _events(
        self,
        deadline: float | None,
        *,
        check_stop: bool = True,
        window: Callable[[], tuple[float | None, str]] | None = None,
    ) -> Iterator[tuple[str, Any]]:
        """共享的有界取块循环：停止核对、绝对截止/阶段窗口、传输层超时归属。

        每次轮询本身就是有界切片（无块至多 0.5s 一醒），停止在同一轮询上
        及时中断，消费线程不需要第二条监视线程。``window`` 每次轮询返回
        ``(绝对截止, 阶段名)``；与 overall 预算取更紧者执行，到期按该阶段
        归属抛 :class:`NativeTimeoutError`（``first_response`` /
        ``idle_chunk``，overall 绑定时 ``response_total``）。泵的传输层
        ReadTimeout 也在同一供应器上如实归属，不会越过消费者窗口先触发。
        """
        while True:
            if check_stop:
                run_stop = _current_run_stop()
                if run_stop is not None:
                    raise run_stop
            effective = deadline
            phase = "response_total"
            if window is not None:
                window_deadline, window_phase = window()
                if window_deadline is not None and (
                    effective is None or window_deadline < effective
                ):
                    effective = window_deadline
                    phase = window_phase
            wait: float | None
            if effective is not None:
                wait = effective - monotonic()
                if wait <= 0:
                    raise NativeTimeoutError(
                        "native transport budget exhausted while bytes were "
                        "still arriving",
                        failoverable=True,
                        timeout_phase=phase,
                    )
            else:
                wait = 0.25
            try:
                kind, payload = self._queue.get(
                    timeout=min(wait, 0.5) if effective is not None else wait
                )
            except Empty:
                continue
            if kind == "error":
                if window is not None and isinstance(payload, httpx.TimeoutException):
                    raise NativeTimeoutError(
                        "native transport read timeout while bytes were "
                        "still arriving",
                        failoverable=True,
                        timeout_phase=_effective_window_phase(deadline, window),
                    ) from payload
                raise payload
            yield kind, payload

    def wait_for_headers(
        self,
        deadline: float | None,
        *,
        check_stop: bool = True,
        window: Callable[[], tuple[float | None, str]] | None = None,
    ) -> httpx.Response:
        """等待泵线程完成物理 send 并返回响应（headers 已到）。

        绝对截止与阶段窗口在消费侧执行（逐字节滴灌的半截 header 无法重置
        它）；到期由调用方 ``stop()`` 关闭物理传输后传播
        :class:`NativeTimeoutError`。对端在 header 前干净断开按供应商错误
        处理。``check_stop`` 显式声明 header 等待期的停止核对策略：流式
        请求核对（send 在途零出站及时终局），非流式不核对（已 admitted
        的调用与后续 body 读同一记账语义）。
        """
        for kind, payload in self._events(
            deadline, check_stop=check_stop, window=window
        ):
            if kind == "headers":
                # 泵线程只以 ("headers", httpx.Response) 入队；队列载荷是宽
                # Any，显式收窄到声明返回类型。
                return cast(httpx.Response, payload)
            if kind == "eof":
                raise NativeProviderError(
                    "native transport closed before response headers"
                )
            # bytes 不会先于 headers 出现；防御性跳过。
        raise NativeProviderError("native transport closed before response headers")

    def chunks(
        self,
        deadline: float | None,
        *,
        check_stop: bool = True,
        window: Callable[[], tuple[float | None, str]] | None = None,
    ) -> Iterator[bytes]:
        """按绝对预算产出字节块；预算耗尽抛 :class:`NativeTimeoutError`。

        流消费（默认）在每次取块前核对停止事实——owning run 的停止或请求
        级探针；``_LimitedStream.__next__`` 既有分类随后落终态并归还名额。
        非流式响应体读取（``check_stop=False``）不在途中中断：#183 语义是
        已出站的完整响应返回后按取消事实记账，取消只阻止新工作。

        body 读取阶段（流式 SSE 与非流式 JSON 共用的唯一 body 边界）的
        传输失败在这里归一为既有可回退 native 错误，不再把 httpx 原始
        异常漏过部署循环（对端在声明 Content-Length 前断开、半截响应等）：
        header 等待期的 send/连接归因仍由 ``wait_for_headers`` →
        ``_raise_for_send_failure`` 专用路径持有，出站事实已在 header
        成功后记账。零交付时 ``failoverable=True`` 交还部署推进；已有
        交付事实的部分交付终局优先级由 ``NativeStreamIterator``
        ``_finalize_stop`` 既有裁定保持。
        """
        try:
            for kind, payload in self._events(
                deadline, check_stop=check_stop, window=window
            ):
                if kind == "eof":
                    return
                if kind == "headers":
                    # headers 已被 wait_for_headers 消费；body 模式不会出现。
                    continue
                yield payload
        except httpx.TimeoutException as exc:
            # 传输层超时：有窗口路径已在 _events 按阶段归属转换（到不了
            # 这里）；无窗口（普通路径）body 读同受共享总体预算。
            raise NativeTimeoutError(
                "native transport read timeout while bytes were "
                "still arriving",
                failoverable=True,
                timeout_phase="response_total",
            ) from exc
        except httpx.HTTPError as exc:
            # 类型化保持与 send 失败同一文案家族（只含异常类名，无请求内容）。
            raise NativeProviderError(
                f"native transport request failed: {type(exc).__name__}"
            ) from exc

    def stop(self) -> None:
        # 幂等：终结出口（_finalize_stop 与既有 close 收尾）会先后到达，
        # 第二次直接返回，不重复 join。
        if self._joined:
            return
        self._joined = True
        self._stop.set()
        # 仅在泵线程仍活（可能阻塞在 socket 读/connect 上）时中止传输：
        # 自然耗尽路径（读已到 EOF、线程已退出）不触碰低层 socket。
        if self._thread.is_alive():
            if self._response is not None:
                _unblock_response_reader(self._response)
            elif self._wire_stream is not None:
                # send 在途（header 未到）且连接已建立：shutdown 该连接流
                # 唤醒阻塞在 header 读上的 send。
                self._shutdown_wire_stream()
            elif self._client is not None:
                # 连接尚未完成：先关 client/连接池中止 send 再做有界 join
                # ——close 先拆掉传输，send 线程尽快退出，不会与后续模型
                # 竞争（名额在 call 返回/抛出后才释放，传输已先收敛）。
                try:
                    self._client.close()
                except Exception:  # noqa: BLE001 - 关闭失败不影响名额释放
                    pass
        try:
            if self._response is not None:
                self._response.close()
        except Exception:  # noqa: BLE001 - 关闭失败不影响名额释放
            pass
        self._thread.join(timeout=0.5)

    def _shutdown_wire_stream(self) -> None:
        """shutdown send 在途连接的底层 socket（唤醒阻塞的 header 读）。"""
        get_extra = getattr(self._wire_stream, "get_extra_info", None)
        if get_extra is None:
            return
        try:
            sock = get_extra("socket")
        except Exception:  # noqa: BLE001 - 扩展信息缺失不阻塞收尾
            return
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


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


def _raise_if_quota(status: int, payload: dict[str, Any] | None) -> None:
    """Only explicit provider errors can authorize quota failover, never generated text."""
    error = (payload or {}).get("error")
    if status != 429:
        if not isinstance(error, Mapping) or status == 401:
            return
        codes = {"429", "rate_limit_exceeded", "rate_limit_error", "insufficient_quota",
                 "quota_exceeded", "insufficient_balance", "usage_limit_reached"}
        if not any(str(error.get(key)).lower() in codes for key in ("type", "code")):
            return
    raise NativeRateLimitError(
        f"model quota or rate limit reached (HTTP {status})", status_code=status, body=payload
    )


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


def extract_stream_text(chunk: Any) -> str:
    """Extract provider-agnostic text delta from a streaming chunk."""
    choices = (
        chunk.get("choices")
        if isinstance(chunk, dict)
        else getattr(chunk, "choices", None)
    )
    if not choices:
        return ""

    choice = choices[0]
    delta = (
        choice.get("delta")
        if isinstance(choice, dict)
        else getattr(choice, "delta", None)
    )
    message = (
        choice.get("message")
        if isinstance(choice, dict)
        else getattr(choice, "message", None)
    )

    content: Any = None
    if isinstance(delta, dict):
        content = delta.get("content")
    elif isinstance(delta, str):
        content = delta
    elif delta is not None:
        content = getattr(delta, "content", None)

    if content is None:
        if isinstance(message, dict):
            content = message.get("content")
        elif message is not None:
            content = getattr(message, "content", None)

    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)

    return content if isinstance(content, str) else ""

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
        first_frame_deadline: float | None = None,
        idle_chunk_timeout: float | None = None,
    ) -> None:
        self._pump = pump
        self._client = client
        self._attempt = attempt
        self._deadline = deadline
        self._wire_model = wire_model
        self._first_frame_deadline = first_frame_deadline
        self._idle_chunk_timeout = idle_chunk_timeout
        self._phase_windows = first_frame_deadline is not None
        self._window_deadline = first_frame_deadline
        self._window_phase = "first_response"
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

    @property
    def delivered_chars(self) -> int:
        """已向调用方交付的内容字符数（无重放决策的结构化事实）。"""
        return self._delivered_chars

    @property
    def delivered_tool_calls(self) -> bool:
        """是否已交付过工具调用 delta（调用方不得重放）。"""
        return self._delivered_tool_calls

    def _window(self) -> tuple[float | None, str]:
        """当前阶段窗口 ``(绝对截止, 阶段名)``；无窗口注入时恒 None。

        首帧窗口从物理出站起算（header+首帧同窗）；首帧产出后切换为
        ``产出时刻 + 闲时窗口`` 的绝对截止，轮询切片不会延展它。
        """
        if not self._phase_windows:
            return None, "response_total"
        return self._window_deadline, self._window_phase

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
        for raw in self._pump.chunks(
            self._deadline,
            window=self._window if self._phase_windows else None,
        ):
            self._line_buffer += raw
            if self._line_buffer.lstrip().startswith(b"{"):
                # A JSON error body can span lines and network chunks.
                continue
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
                    if self._idle_chunk_timeout is not None:
                        # 绝对截止在产出时刻定格：轮询切片与消费耗时都不延展。
                        self._window_deadline = (
                            monotonic() + self._idle_chunk_timeout
                        )
                    self._window_phase = "idle_chunk"
                    yield chunk
                elif self._exhausted:
                    # _handle_line 遇到 [DONE] 时置位：立即结束。
                    return
        # 有些网关对流式请求直接返回一个无换行的 JSON 错误体。
        if self._line_buffer:
            tail = self._line_buffer.decode("utf-8", errors="replace").strip()
            frame = _parse_json_object(tail.removeprefix("data:"))
            if frame and "error" in frame:
                self._chunk_from_frame(frame)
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
        _raise_if_quota(200, frame)
        if choices and isinstance(choices[0], Mapping):
            finish = choices[0].get("finish_reason")
            if finish:
                self._finish = str(finish)
                self._terminal_seen = True
                # 观测事实先写 attempt：截断优先级由 _LimitedStream 裁定。
                if self._attempt is not None:
                    self._attempt.finish_reason = str(finish)
            delta = choices[0].get("delta")
            self._delivered_chars += len(extract_stream_text(chunk))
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


def dispatch_native_plan(
    plan: NativePlan,
    call_kwargs: dict[str, Any],
    *,
    stream_windows: tuple[float, float] | None = None,
    stream_consumer: Callable[[Any], Any] | None = None,
    send: Callable[[int, dict[str, Any]], Any] | None = None,
) -> Any:
    """按配置次序尝试部署；每个物理请求一个审计事实，预算跨尝试共享。

    ``stream_windows``：可选 ``(首帧窗口, 闲时窗口)`` 秒。注入后每个物理
    请求按 Agent 语义携带阶段窗口（header+首帧同窗、其后逐读闲时窗口，
    均从该次出站的单调时钟派生）；overall 共享预算仍由 ``timeout`` 派生。
    未注入时各部署行为与 #183 保持一致。

    ``stream_consumer``：流式调用（``stream=True``）的逐部署消费回调，在
    派发方调用线程内执行（业务 attempt scope、研究运行归属与停止探针随
    调用线程环境上下文成立，无跨线程上下文拷贝）。每个部署经
    :func:`limited_completion` 返回流对象后即交回调完整消费：可回退的流内
    传输失败（含纯元数据流干净结束无终结帧，由消费方按 ``terminal_seen``
    与零交付事实归类）在共享预算余量内推进到下一部署并独立重新消费——
    失败部署的元数据帧与用量不进入下一部署的消费结果；取消与已交付内容
    后的部分交付终局（``failoverable=False``）原样上抛，跨部署零重放。
    胜者部署的消费产物原样作为返回值。不提供回调时保持既有非流式语义：
    部署循环内同步推进。
    """
    timeout = call_kwargs.get("timeout")
    deadline = (
        monotonic() + float(timeout)
        if isinstance(timeout, (int, float)) and float(timeout) > 0
        else None
    )

    def _dispatch_deployment(index: int) -> Any:
        deployment = plan.deployments[index]
        attempt_kwargs = dict(call_kwargs)
        if stream_windows is not None:
            attempt_kwargs["_native_stream_windows"] = stream_windows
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
        if send is not None:
            return send(index, attempt_kwargs)
        from functools import partial

        from src.llm.concurrency import limited_completion

        return limited_completion(
            partial(native_completion, deployment), **attempt_kwargs
        )

    def _consume(stream: Any) -> Any:
        assert stream_consumer is not None
        try:
            return stream_consumer(stream)
        finally:
            # 消费回调异常穿越时幂等收尾传输（名额归还、审计落行）；自然
            # 耗尽/迭代异常路径已由 ``_LimitedStream`` 自身终结，此处为
            # 兜底，确保下一部署派发前当前流已定案（无收尾竞争）。
            close = getattr(stream, "close", None)
            if close is not None:
                close()

    last_error: NativeTransportError | None = None
    for index in range(len(plan.deployments)):
        try:
            result = _dispatch_deployment(index)
            if stream_consumer is not None and call_kwargs.get("stream"):
                return _consume(result)
            return result
        except NativeTransportError as exc:
            if not exc.failoverable:
                raise
            last_error = exc
    raise last_error if last_error is not None else NativeProviderError(
        "native plan has no deployments"
    )


def native_completion_text(
    plan: NativePlan,
    call_kwargs: dict[str, Any],
    *,
    config: "Config",
    logger: Any | None = None,
    allow_quota_backup: bool = False,
) -> str:
    """非流式原生请求的共享文本 shim（issue #186）。

    产业链/研究评分等既有 ``limited_completion(litellm.completion)``
    直调点在原生 opt-in 下的统一出口：经 :func:`dispatch_native_plan`
    发送一次物理请求（admission、逐请求审计与预算语义与 #183 完全一致），
    再按响应字典契约提取首个 choice 的文本内容。``config`` 是调用方解析
    别名/计划时所用的同一份快照，贯穿预算、MiniMax effort、生成参数与
    恢复缓存键——别名解析与实际发送之间即使发生设置保存也不错配。请求
    准备与 Agent/分析路径同源：按计划部署的 wire 模型做 MiniMax
    thinking/effort 整形，生成参数（温度指令 + 已学习的参数恢复缓存）由
    :func:`apply_litellm_generation_params` 统一套用；生成参数被网关拒绝
    时经 :func:`call_litellm_with_param_recovery` 按共享恢复机制重试一次
    并按 ``config.llm_model_list`` 键记忆。调用方未给显式正 ``timeout``
    时套用配置的 ``llm_stream_response_timeout`` 每调用硬上限，避免无界
    请求占住并发名额；显式预算原样保留。
    返回空字符串表示响应无文本内容（与既有 ``content or ""`` 语义一致），
    结构失败原样抛出，由调用方既有异常分支兜底。
    """
    from src.llm.errors import call_litellm_with_param_recovery
    from src.llm.generation_params import (
        apply_litellm_generation_params,
        apply_minimax_reasoning_params,
    )

    effective_kwargs = dict(call_kwargs)
    timeout = effective_kwargs.get("timeout")
    if not isinstance(timeout, (int, float)) or float(timeout) <= 0:
        # 直调点无显式调用预算时套用既有每调用硬上限：原生物理请求不能像
        # ``httpx.Client(timeout=None)`` 那样无限占用唯一并发名额（legacy
        # LiteLLM 路径自身有默认请求超时）。显式正预算原样保留；该值经
        # dispatch 的共享预算传导到参数恢复重试与备用部署。
        effective_kwargs["timeout"] = float(config.llm_stream_response_timeout)
    # 共享既有 Agent/分析路径的 MiniMax/generation 准备：整形对象是别名
    # 解析出的各部署 wire 模型（entry_params.model 自带 provider 限定，
    # 别名本身不含模型名——直传会漏掉匹配）；生成参数随后统一套用，
    # 进程内已学习的参数恢复经此读取，重复提取不再重发已知被拒参数。
    wire_models = [
        str(deployment.entry_params.get("model") or deployment.wire_model)
        for deployment in plan.deployments
    ]
    effective_kwargs = apply_minimax_reasoning_params(
        effective_kwargs, wire_models, config.minimax_reasoning_effort
    )
    effective_kwargs = apply_litellm_generation_params(
        effective_kwargs,
        plan.alias,
        effective_kwargs.get("temperature"),
        model_list=config.llm_model_list,
    )
    started_at = monotonic()
    try:
        payload = call_litellm_with_param_recovery(
            lambda kwargs: dispatch_native_plan(plan, kwargs),
            model=plan.alias,
            call_kwargs=effective_kwargs,
            model_list=config.llm_model_list,
            logger=logger,
            log_label="[NativeTransport]",
        )
    except NativeRateLimitError:
        backup = getattr(config, "quota_fallback_deployment", None)
        if not allow_quota_backup or not isinstance(backup, dict) or backup["model_name"] == plan.alias:
            raise
        reserve = resolve_native_plan(backup["model_name"], [backup])
        if reserve is None:
            raise
        remaining = float(effective_kwargs["timeout"]) - (monotonic() - started_at)
        if remaining <= 0:
            raise NativeTimeoutError("no budget for quota backup", timeout_phase="call_budget") from None
        from src.config import model_attempt_config

        return native_completion_text(
            reserve, dict(call_kwargs, model=reserve.alias, timeout=remaining),
            config=model_attempt_config(config, reserve.alias), logger=logger,
        )
    choices = payload.get("choices") if isinstance(payload, dict) else None
    if choices and isinstance(choices[0], dict):
        content = (choices[0].get("message") or {}).get("content")
        if isinstance(content, str):
            return content
    return ""
