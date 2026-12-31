# -*- coding: utf-8 -*-
"""issue #183 原生 HTTPX/SSE 传输边界。

全部用例走回环 HTTP/SSE 供应商（ThreadingHTTPServer），不 mock 传输/账本/名额层，
不产生真实供应商计费调用。断言应用级回执：逐物理请求的审计行、显式零用量与
缺报区分、排队取消零出站、共享单调预算、早关流后名额归还、部分结果语义。
"""

import json
import os
import select
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest


# ---------------------------------------------------------------------------
# 回环供应商：按脚本逐请求消费行为；记录每个物理请求的事实。
# ---------------------------------------------------------------------------


@pytest.fixture
def provider() -> Iterator[tuple[str, dict[str, Any]]]:
    state: dict[str, Any] = {
        "script": [],
        "requests": [],
        "count": 0,
        "active": 0,
        "peak": 0,
        # drip_headers 用例：客户端物理关闭相对请求接收的延迟（秒）。
        "closes": [],
    }
    lock = threading.Lock()

    def sse_bytes(frames: list[dict[str, Any]], *, done: bool = True) -> bytes:
        out = bytearray()
        for frame in frames:
            out += ("data: " + json.dumps(frame) + "\n\n").encode()
        if done:
            out += b"data: [DONE]\n\n"
        return bytes(out)

    class Provider(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: Any) -> None:
            pass

        def do_GET(self) -> None:  # noqa: N802 - http.server 协议
            body = json.dumps(
                {k: state[k] for k in ("count", "active", "peak")}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _record(self, body: dict[str, Any]) -> None:
            headers = {
                key: value
                for key, value in self.headers.items()
                if key.lower() in {"authorization", "x-api-key", "content-type", "accept", "cookie", "host"}
                or key.lower().startswith("x-fixture")
            }
            # 重复同名 header 原样收集：Authorization 双发回归需要看到两笔。
            auth_values = [
                value
                for key, value in self.headers.items()
                if key.lower() == "authorization"
            ]
            with lock:
                state["count"] += 1
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
                state["requests"].append(
                    {
                        "path": self.path,
                        "headers": headers,
                        "auth_values": auth_values,
                        "body": body,
                    }
                )

        def _finish(self) -> None:
            with lock:
                state["active"] -= 1

        def do_POST(self) -> None:  # noqa: N802 - http.server 协议
            try:
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                request = json.loads(raw or b"{}")
                self._record(request)
                with lock:
                    behavior = dict(state["script"].pop(0)) if state["script"] else {}
                mode = behavior.get("mode", "json")
                if behavior.get("sleep"):
                    time.sleep(float(behavior["sleep"]))
                if mode == "status":
                    payload = behavior.get("payload", b'{"error":{"message":"boom"}}')
                    if isinstance(payload, (dict, str)):
                        payload = json.dumps(payload).encode()
                    self.send_response(int(behavior.get("code", 500)))
                    if behavior.get("location"):
                        self.send_header("Location", behavior["location"])
                    if behavior.get("cookie"):
                        self.send_header("Set-Cookie", "account=A; Path=/")
                    if content_type := behavior.get("content_type", "application/json"):
                        self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if mode == "drip_headers":
                    # 半截响应 header 按 interval 逐字节滴灌：header 等待
                    # 必须受总体预算的绝对截止约束（httpx 不活动超时会被
                    # 滴灌不断重置）；到期后的物理关闭必须送达服务端。
                    sent_at = time.monotonic()
                    try:
                        self.connection.sendall(
                            b"HTTP/1.1 200 OK\r\n"
                            b"Content-Type: text/event-stream\r\nX-Drip: "
                        )
                        deadline = time.monotonic() + float(
                            behavior.get("for_seconds", 30)
                        )
                        while time.monotonic() < deadline:
                            ready, _, _ = select.select(
                                [self.connection],
                                [],
                                [],
                                float(behavior.get("interval", 0.06)),
                            )
                            if ready and not self.connection.recv(1):
                                with lock:
                                    state["closes"].append(time.monotonic() - sent_at)
                                return
                            self.connection.sendall(b"x")
                    except OSError:
                        with lock:
                            state["closes"].append(time.monotonic() - sent_at)
                    return
                if mode == "drip":
                    # 永远滴合法元数据帧、永不终结：只受客户端共享单调预算约束。
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    frame = (
                        "data: "
                        + json.dumps({
                            "id": "drip",
                            "object": "chat.completion.chunk",
                            "model": request.get("model", "fixture"),
                            "choices": [{"index": 0, "delta": {}, "finish_reason": None}],
                        })
                        + "\n\n"
                    ).encode()
                    deadline = time.monotonic() + float(behavior.get("for_seconds", 30))
                    try:
                        while time.monotonic() < deadline:
                            self.wfile.write(frame)
                            self.wfile.flush()
                            time.sleep(float(behavior.get("interval", 0.03)))
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    return
                if mode == "drip_raw":
                    # 反例回归：字节持续到达但永远不形成完整 SSE 行
                    # （iter_lines 会缓冲未完成行）；同样必须受绝对预算约束。
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    deadline = time.monotonic() + float(behavior.get("for_seconds", 30))
                    try:
                        while time.monotonic() < deadline:
                            self.wfile.write(
                                b'data: {"id":"raw","choices":[{"delta":{}}]}'
                            )  # 无换行、无空行
                            self.wfile.flush()
                            time.sleep(float(behavior.get("interval", 0.02)))
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    return
                if mode == "sse":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    frames = behavior["frames"]
                    if behavior.get("conditional_usage") and not request.get("stream_options", {}).get("include_usage"):
                        frames = [frame for frame in frames if "usage" not in frame]
                    payload = sse_bytes(frames, done=behavior.get("done", True))
                    self.wfile.write(payload)
                    return
                if mode == "sse_then_drip":
                    # 先发出给定帧，随后滴合法元数据帧、永不终结：
                    # 已交付内容后的超时必须落在结构化部分交付语义上。
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    payload = sse_bytes(behavior.get("frames", []), done=False)
                    self.wfile.write(payload)
                    self.wfile.flush()
                    frame = (
                        "data: "
                        + json.dumps({
                            "id": "drip",
                            "object": "chat.completion.chunk",
                            "model": request.get("model", "fixture"),
                            "choices": [{"index": 0, "delta": {}, "finish_reason": None}],
                        })
                        + "\n\n"
                    ).encode()
                    deadline = time.monotonic() + float(behavior.get("for_seconds", 30))
                    try:
                        while time.monotonic() < deadline:
                            self.wfile.write(frame)
                            self.wfile.flush()
                            time.sleep(float(behavior.get("interval", 0.03)))
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    return
                if mode == "sse_then_drop":
                    # 发出给定帧后直接断开连接（无终结帧）。content_length_extra
                    # 声明超出实际写出的 Content-Length：对端在声明长度前关闭
                    # → httpx 截断传输失败（区别于不声明长度时的干净 EOF）。
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    payload = sse_bytes(behavior["frames"], done=False)
                    extra = int(behavior.get("content_length_extra") or 0)
                    if extra:
                        self.send_header("Content-Length", str(len(payload) + extra))
                    self.end_headers()
                    self.wfile.write(payload)
                    self.wfile.flush()
                    self.close_connection = True
                    return
                # 默认：标准 chat.completion JSON 响应。
                usage = behavior.get(
                    "usage", {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
                )
                body: dict[str, Any] = {
                    "id": "fixture",
                    "object": "chat.completion",
                    "created": 0,
                    "model": request.get("model", "fixture"),
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {
                                "role": "assistant",
                                "content": behavior.get("content", '{"status":"ok"}'),
                            },
                        }
                    ],
                }
                if usage is not None:
                    body["usage"] = usage
                payload = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                self._finish()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def run_native(
    tmp_path: Path,
    base: str,
    script: str,
    *,
    deployments: list[dict[str, Any]] | None = None,
    legacy: bool = False,
    native: bool = True,
    extra_env: dict[str, str] | None = None,
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    """无菌环境子进程：真实 Config/Analyzer/账本/名额 + 回环供应商。

    默认写单部署 YAML（与生效配置同形）；``legacy=True`` 时改用 legacy
    环境模式（无 LITELLM_CONFIG），用于验证旧环境变量入口下的部署解析。
    """
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR")}
    env.update(
        ENV_FILE=str(tmp_path / "absent.env"),
        LITELLM_MODEL="openai/fixture",
        DATABASE_PATH=str(tmp_path / "db.sqlite"),
        DEEP_RESEARCH_LLM_CONCURRENCY="1",
        NO_PROXY="127.0.0.1,localhost",
        no_proxy="127.0.0.1,localhost",
    )
    if legacy:
        env["OPENAI_API_KEY"] = "fixture-key"
        env["OPENAI_API_BASE"] = base
    else:
        config = tmp_path / "models.yaml"
        entries = deployments or [
            {"model_name": "openai/fixture", "api_base": base, "api_key": "fixture-key"}
        ]
        lines = ["model_list:"]
        for entry in entries:
            lines.append(f"  - model_name: {entry['model_name']}")
            lines.append("    litellm_params:")
            lines.append(f"      model: {entry['model_name']}")
            lines.append(f"      api_base: {entry['api_base']}")
            lines.append(f"      api_key: {entry['api_key']}")
            for extra_key, extra_value in entry.items():
                if extra_key in {"model_name", "api_base", "api_key"}:
                    continue
                lines.append(f"      {extra_key}: {extra_value}")
        config.write_text("\n".join(lines) + "\n")
        env["LITELLM_CONFIG"] = str(config)
    if native:
        env["LLM_NATIVE_TRANSPORT"] = "native"
    env.update(extra_env or {})
    prelude = (
        "import json, sys, time, urllib.request\n"
        "from src.core.research_run import ResearchRun\n"
        "from src.analyzer import GeminiAnalyzer\n"
        "base = sys.argv[1]\n"
    )
    return subprocess.run(
        [sys.executable, "-c", prelude + script, base],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=str(Path(__file__).resolve().parent.parent),
    )


def assert_native_active(result: subprocess.CompletedProcess[str]) -> None:
    """防止重新引入已退役的发送路径。"""
    assert "keeps the LiteLLM path" not in (result.stdout + result.stderr), (
        result.stdout + result.stderr
    )


def attempt_rows(result: subprocess.CompletedProcess[str]) -> list[dict[str, Any]]:
    """子进程打印的 JSON 行：run.attempts 的关键字段。

    检查账本前先排除旧传输路径重新启用的迹象。
    """
    lines = [line for line in result.stdout.splitlines() if line.startswith("ATTEMPTS:")]
    assert lines, f"missing ATTEMPTS line; stdout={result.stdout!r} stderr={result.stderr!r}"
    combined = result.stdout + result.stderr
    assert "keeps the LiteLLM path" not in combined, combined
    return json.loads(lines[-1][len("ATTEMPTS:") :])


_LEDGER_KEYS = (
    "target_model",
    "wire_model",
    "outbound",
    "transport_observed",
    "status",
    "usage_presence",
    "usage_provided",
    "finish_reason",
    "timeout_phase",
)


def print_attempts_expr() -> str:
    keys = ", ".join(repr(k) for k in _LEDGER_KEYS)
    return (
        'print("ATTEMPTS:" + json.dumps([{k: getattr(a, k) for k in (' + keys + ')}'
        " for a in run.attempts], default=str))\n"
    )


# ---------------------------------------------------------------------------
# 普通分析入口：非流式、备用部署、用量回执。
# ---------------------------------------------------------------------------


def test_native_non_stream_request_shape_text_and_ledger(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [{}]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    text = GeminiAnalyzer().generate_text("hello")
    assert text == \'{{"status":"ok"}}\', text
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    request = observed["requests"][0]
    assert request["path"] == "/v1/chat/completions"
    assert request["headers"]["Authorization"].startswith("Bearer ")
    assert request["body"]["model"] == "fixture"  # openai/ 前缀剥离
    assert request["body"]["max_tokens"]
    assert "api_key" not in json.dumps(request["body"])
    rows = attempt_rows(result)
    assert len(rows) == 1
    row = rows[0]
    assert row["outbound"] is True
    assert row["wire_model"] == "fixture"
    assert row["status"] == "ok"
    assert row["usage_presence"] == "provided"
    assert row["usage_provided"]["prompt_tokens"] == 11


def test_first_deployment_fails_backup_succeeds_one_row_per_request(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [{"mode": "status", "code": 500}, {}]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    text = GeminiAnalyzer().generate_text("hello")
    assert text == \'{{"status":"ok"}}\', text
{print_attempts_expr()}''',
        deployments=[
            {"model_name": "openai/fixture", "api_base": base, "api_key": "k-fail"},
            {"model_name": "openai/fixture", "api_base": base, "api_key": "k-ok"},
        ],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 2
    # 备用部署使用自己的凭据。
    assert observed["requests"][0]["headers"]["Authorization"].endswith("k-fail")
    assert observed["requests"][1]["headers"]["Authorization"].endswith("k-ok")
    rows = attempt_rows(result)
    assert len(rows) == 2
    assert rows[0]["status"] == "provider_error" and rows[0]["outbound"] is True
    assert rows[1]["status"] == "ok" and rows[1]["outbound"] is True


def test_explicit_zero_usage_vs_missing_usage(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [
        {"usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}},
        {"usage": None},
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    assert GeminiAnalyzer().generate_text("a")
    assert GeminiAnalyzer().generate_text("b")
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    rows = attempt_rows(result)
    assert rows[0]["usage_presence"] == "provided"
    assert rows[0]["usage_provided"]["total_tokens"] == 0
    assert rows[1]["usage_presence"] == "absent"
    assert rows[1]["usage_provided"] == {}


# ---------------------------------------------------------------------------
# 流式：用量尾帧、早关流归还名额、元数据滴流共享预算、部分结果语义。
# ---------------------------------------------------------------------------


def _content_frame(text: str) -> dict[str, Any]:
    return {
        "id": "fixture",
        "object": "chat.completion.chunk",
        "model": "fixture",
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
    }


def _finish_frame(reason: str = "stop") -> dict[str, Any]:
    return {
        "id": "fixture",
        "object": "chat.completion.chunk",
        "model": "fixture",
        "choices": [{"index": 0, "delta": {}, "finish_reason": reason}],
    }


def _metadata_frame() -> dict[str, Any]:
    """纯元数据帧：无内容 delta、无终结标记。"""
    return {
        "id": "fixture",
        "object": "chat.completion.chunk",
        "model": "fixture",
        "choices": [{"index": 0, "delta": {}, "finish_reason": None}],
    }


def _usage_frame(usage: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "id": "fixture",
        "object": "chat.completion.chunk",
        "model": "fixture",
        "choices": [],
        "usage": usage
        or {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
    }


def test_native_stream_consumes_content_usage_and_finishes(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [
        {
            "mode": "sse",
            "frames": [
                _content_frame("_part1_" + "甲" * 150),
                _content_frame("part2" + "乙" * 150),
                _finish_frame(),
                _usage_frame(),
            ],
        }
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    text = GeminiAnalyzer()._call_litellm(
        "hello", {{"max_tokens": 64, "temperature": 0.7}}, stream=True
    )
    assert "_part1_" in text[0] and "part2" in text[0], text[0][:120]
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    request = observed["requests"][0]
    assert request["body"]["stream"] is True
    assert request["body"]["stream_options"] == {"include_usage": True}
    rows = attempt_rows(result)
    assert rows[0]["status"] == "ok"
    assert rows[0]["usage_presence"] == "provided"
    assert rows[0]["usage_provided"]["total_tokens"] == 8


def test_stream_early_close_releases_slot_and_marks_truncated(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [
        {"mode": "sse", "frames": [_content_frame("chunk1"), _content_frame("chunk2")]},
        {},
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    analyzer = GeminiAnalyzer()
    stream = analyzer._dispatch_litellm_completion(
        "openai/fixture",
        {{"model": "openai/fixture", "messages": [{{"role": "user", "content": "hi"}}],
          "max_tokens": 64, "timeout": 10.0, "temperature": 0.7, "stream": True}},
        config=analyzer._get_runtime_config(),
    )
    first = next(iter(stream))
    assert first is not None
    stream.close()
    time.sleep(0.05)
    # 名额已归还：并发=1 下同一进程内立刻再发一请求应成功。
    text = analyzer.generate_text("again")
    assert text, text
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 2
    rows = attempt_rows(result)
    assert rows[0]["status"] == "truncated"
    assert rows[0]["outbound"] is True
    assert rows[1]["status"] == "ok"


def test_metadata_drip_stream_is_bounded_by_shared_deadline(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [{"mode": "drip", "interval": 0.02, "for_seconds": 30}]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    analyzer = GeminiAnalyzer()
    start = time.monotonic()
    try:
        analyzer._call_litellm("hello", {{"max_tokens": 64, "temperature": 0.7,
                                          "timeout_seconds": 3.0}}, stream=True)
        raise SystemExit("expected failure")
    except Exception:
        pass
    elapsed = time.monotonic() - start
    assert elapsed < 25, elapsed  # 滴流只受共享预算约束，必须有界返回
{print_attempts_expr()}''',
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    # 滴流只产生一个物理请求；预算耗尽后非流式回退零出站。
    assert observed["count"] == 1
    rows = attempt_rows(result)
    assert rows[0]["status"] == "timeout"
    assert rows[0]["outbound"] is True
    assert rows[0]["timeout_phase"] in {"response_total", "call_budget"}
    assert rows[1]["status"] == "queue_timeout"
    assert rows[1]["outbound"] is False


@pytest.mark.parametrize(
    ("content_length_extra", "expected_cause"),
    [(0, "eof_without_terminal"), (512, "transport_error")],
)
def test_buffered_stream_drop_structured_partial_no_replay(
    tmp_path: Path,
    provider: tuple[str, dict[str, Any]],
    content_length_extra: int,
    expected_cause: str,
) -> None:
    """分析器私有缓冲的流中断（部分文本从未到达调用方）→ 结构化部分交付终局。

    #194 时序契约：已向流消费交付过有意义文本的物理请求不得被同请求
    重放（同别名部署推进/非流式回退都不再重发）——progress 回调只收到
    字符计数值，"PARTIAL-" 文本从未作为文本暴露给调用方，调用方拿到
    结构化部分交付错误（零内部重试、恰好一次物理出站、截断终态）。中断
    形态参数化：干净 EOF（cause=eof_without_terminal）与声明 Content-Length
    超出实际写出的截断（cause=transport_error），两者都保持零重放优先。
    """
    base, observed = provider
    observed["script"] = [
        {
            "mode": "sse_then_drop",
            "frames": [_content_frame("PARTIAL-")],
            "content_length_extra": content_length_extra,
        },
        {"content": "FRESH-FULL-TEXT"},
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
from src.llm.native_transport import NativePartialDeliveryError
run = ResearchRun(60)
with run.bind():
    progress: list[int] = []
    try:
        GeminiAnalyzer()._call_litellm(
            "hello",
            {{"max_tokens": 64, "temperature": 0.7}},
            stream=True,
            stream_progress_callback=progress.append,
        )
        raise SystemExit("expected partial delivery error")
    except NativePartialDeliveryError as exc:
        assert exc.delivered_chars == len("PARTIAL-"), vars(exc)
        assert exc.cause == {expected_cause!r}, exc.cause
    assert all(isinstance(v, int) for v in progress), progress  # 只交付计数，不交付文本
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    # 零内部重试：已交付文本的请求不再开第二次物理尝试（JSON 脚本不得被消费）。
    assert observed["count"] == 1
    rows = attempt_rows(result)
    assert rows[0]["status"] == "truncated" and rows[0]["outbound"] is True


def test_delivered_delta_then_drop_structured_partial_and_no_internal_retry(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """交付边界：调用方已收到内容 delta 后断流 → 结构化部分交付错误，零内部重试。

    原生边界自身从不重试已交付调用；重试决策属于调用方适配层（#185 依赖该
    结构化信号，不需猜测）。错误携带已交付字符数。
    """
    base, observed = provider
    observed["script"] = [
        {"mode": "sse_then_drop", "frames": [_content_frame("VISIBLE-DELTA")]},
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    analyzer = GeminiAnalyzer()
    stream = analyzer._dispatch_litellm_completion(
        "openai/fixture",
        {{"model": "openai/fixture", "messages": [{{"role": "user", "content": "hi"}}],
          "max_tokens": 64, "timeout": 10.0, "temperature": 0.7, "stream": True}},
        config=analyzer._get_runtime_config(),
    )
    first = next(iter(stream))
    text = first["choices"][0]["delta"]["content"]
    assert text == "VISIBLE-DELTA", first  # 调用方已收到 delta
    try:
        for _ in stream:
            pass
        raise SystemExit("expected partial delivery error")
    except Exception as exc:
        from src.llm.native_transport import NativePartialDeliveryError
        assert isinstance(exc, NativePartialDeliveryError), (type(exc), exc)
        assert getattr(exc, "delivered_chars", 0) > 0
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1  # 零内部重试：已交付调用不再开第二次模型尝试
    rows = attempt_rows(result)
    assert rows[0]["status"] == "truncated"
    assert rows[0]["outbound"] is True


def test_metadata_only_drop_retries_within_remaining_budget(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """纯元数据帧后断流、预算尚存 → 正向验证按剩余预算重试成功。"""
    base, observed = provider
    observed["script"] = [
        {
            "mode": "sse_then_drop",
            "frames": [_metadata_frame(), _metadata_frame()],
        },
        {"content": "AFTER-META"},
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    start = time.monotonic()
    text = GeminiAnalyzer()._call_litellm(
        "hello", {{"max_tokens": 64, "temperature": 0.7}}, stream=True
    )
    assert text[0] == "AFTER-META", text
    assert time.monotonic() - start < 8
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 2
    rows = attempt_rows(result)
    assert rows[0]["status"] == "truncated" and rows[0]["outbound"] is True
    assert rows[1]["status"] == "ok" and rows[1]["outbound"] is True


@pytest.mark.parametrize("content_length_extra", [0, 512])
def test_ordinary_same_alias_metadata_eof_advances_deployment(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], content_length_extra: int
) -> None:
    """同别名双部署的纯元数据 EOF：普通分析流式推进到同别名下一部署（#194）。

    两个部署同 model_name 不同 api_base：首部署只回角色帧后断流，第二
    部署健康——普通分析不得退回首部署重发 JSON（基线缺陷：SSE+JSON 两次
    出站同落首部署），而是同别名推进并取回备用部署完整流。断流形态参数
    化：不声明长度的干净 EOF，与声明 Content-Length 超出实际写出的截断
    （httpx 截断传输失败同归一为可回退 native 错误，#194 审查复现形态）。
    """
    base, observed = provider
    backup_text = "BACKUP-FINISH-" + "甲" * 200
    observed["script"] = [
        {
            "mode": "sse_then_drop",
            "frames": [_metadata_frame()],
            "content_length_extra": content_length_extra,
        },
        {
            "mode": "sse",
            "frames": [_content_frame(backup_text), _finish_frame()],
        },
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    text = GeminiAnalyzer()._call_litellm(
        "hello", {{"max_tokens": 64, "temperature": 0.7}}, stream=True
    )
    assert text[0] == {backup_text!r}, text
{print_attempts_expr()}''',
        deployments=[
            {"model_name": "openai/fixture", "api_base": base, "api_key": "k-fail"},
            {"model_name": "openai/fixture", "api_base": base + "/backup", "api_key": "k-ok"},
        ],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 2
    assert observed["requests"][0]["path"] == "/v1/chat/completions"
    assert observed["requests"][1]["path"] == "/v1/backup/chat/completions"
    rows = attempt_rows(result)
    # 干净 EOF（流不完整）落 truncated；声明长度的物理截断是传输失败
    # （provider_error）；两者都记出站并交还部署推进。
    assert rows[0]["status"] == (
        "truncated" if not content_length_extra else "provider_error"
    )
    assert rows[0]["outbound"] is True
    assert rows[1]["status"] == "ok" and rows[1]["outbound"] is True


def test_ordinary_idle_after_content_partial_terminal_no_replay(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """已有可见文本后的闲时中断：结构化部分交付终局，零重放（#194）。

    闲时窗口取调用注入的同一 Config 快照（全局环境值不同），中断由原生
    边界裁定（cause=timeout、phase=idle_chunk、交付字符数如实携带）；
    已交付文本的物理请求不得再触发同模型 JSON 重发。
    """
    base, observed = provider
    observed["script"] = [
        {
            "mode": "sse_then_drip",
            "frames": [_content_frame("observable-text")],
            "interval": 3,
            "for_seconds": 30,
        },
        {"content": "unexpected replay"},
    ]
    result = run_native(
        tmp_path,
        base,
        '''
from dataclasses import replace
from src.config import Config
from src.llm.native_transport import NativePartialDeliveryError
run = ResearchRun(60)
config = replace(Config.get_instance(), llm_stream_idle_chunk_timeout=1)
with run.bind():
    try:
        response = GeminiAnalyzer(config=config)._call_litellm(
            "ordinary",
            {"max_tokens": 64, "temperature": 0.7, "timeout_seconds": 4},
            stream=True,
        )
    except NativePartialDeliveryError as exc:
        assert exc.cause == "timeout" and exc.timeout_phase == "idle_chunk", vars(exc)
        assert exc.delivered_chars == len("observable-text"), vars(exc)
    else:
        raise AssertionError(f"published after partial timeout: {response!r}")
''' + print_attempts_expr(),
        extra_env={"LLM_STREAM_IDLE_CHUNK_TIMEOUT": "9"},
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1, observed["requests"]
    assert [row["status"] for row in attempt_rows(result)] == ["truncated"]


def test_ordinary_stream_retains_minimax_settings(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """普通分析 SSE 与 JSON 同形：MiniMax thinking/effort 设置保留在流式请求（#194）。"""
    base, observed = provider
    model = "openai/MiniMax-M3.1-Flash"
    answer = "Controlled provider response. " * 12
    observed["script"] = [
        {"mode": "sse", "frames": [_content_frame(answer), _finish_frame()]}
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
text, model, usage = GeminiAnalyzer()._call_litellm(
    "fixture", {{"max_tokens": 64, "temperature": 0.7}}, stream=True
)
assert text == {answer.strip()!r}, text
''',
        deployments=[{"model_name": model, "api_base": base, "api_key": "fixture-key"}],
        extra_env={"LITELLM_MODEL": model, "MINIMAX_REASONING_EFFORT": "high"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1
    request = observed["requests"][0]["body"]
    assert request["stream"] is True, request
    assert request.get("reasoning_effort") == "high", request
    assert request.get("thinking") == {"type": "adaptive"}, request


@pytest.mark.parametrize(
    ("failure_usage", "failed_row"),
    [
        ({"prompt_tokens": 5, "completion_tokens": 0, "total_tokens": 5}, ["market_review", 5, 5, 1]),
        ({"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}, ["market_review", 0, 0, 1]),
        # 供应商未报用量的真实被拒出站：恰一未知行——legacy 兼容列保持 0
        # 表示，normalized 列 NULL，与显式已知零（normalized=0）可区分。
        (None, ["market_review", 0, None, 1]),
    ],
)
def test_market_review_generate_text_reports_known_failed_and_winner_usage(
    tmp_path: Path,
    provider: tuple[str, dict[str, Any]],
    failure_usage: dict[str, int] | None,
    failed_row: list[Any],
) -> None:
    """大盘复盘原生逐物理请求记账（#194）：失败部署与胜者各行一条。

    两个同别名部署（不同网关路径）：首部署 503（usage 形态参数化：显式
    5 / 显式 0 / 缺席），第二部署成功报 usage 18——SQLite 恰两行
    market_review 审计。被拒部署的真实出站无论是否报用量都恰一行：已报
    用量按原值落行（含已知零），未报用量落未知行（normalized NULL），
    winner 不重复写第二行；两行都带既有 legacy winner 的消息指纹元数据。
    """
    base, observed = provider
    rejection: dict[str, Any] = {"error": {"message": "Controlled primary rejection"}}
    if failure_usage is not None:
        rejection["usage"] = failure_usage
    observed["script"] = [
        {"mode": "status", "code": 503, "payload": rejection},
        {"content": "market winner", "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}},
    ]
    result = run_native(
        tmp_path,
        base,
        '''
import os, sqlite3
from src.storage import DatabaseManager
DatabaseManager.get_instance()
assert GeminiAnalyzer().generate_text("market review") == "market winner"
conn = sqlite3.connect(os.environ["DATABASE_PATH"])
print("USAGE-ROWS:" + json.dumps(conn.execute(
    "SELECT call_type, total_tokens, normalized_total_tokens, "
    "messages_hmac IS NOT NULL FROM llm_usage ORDER BY id"
).fetchall()))
''',
        deployments=[
            {"model_name": "openai/fixture", "api_base": base, "api_key": "fixture-key"},
            {"model_name": "openai/fixture", "api_base": base + "/backup", "api_key": "backup-key"},
        ],
        extra_env={"LITELLM_LOCAL_MODEL_COST_MAP": "True"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 2, observed["requests"]
    rows = [
        json.loads(line.removeprefix("USAGE-ROWS:"))
        for line in result.stdout.splitlines()
        if line.startswith("USAGE-ROWS:")
    ][0]
    assert rows == [
        failed_row,
        ["market_review", 18, 18, 1],
    ], rows


def test_market_review_parse_failure_preserves_reported_usage(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """Invalid response fields must not erase usage or turn a failure into a winner."""
    base, observed = provider
    for index, top, nested in [
        (0, 7, None),
        (None, 7, 99),
        ("malformed", 7, None),
        (None, None, 7),
        (None, None, None),
        ("fixture-key", 0, 99),
    ]:
        choice: dict[str, Any] = {
            "index": index, "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop",
        }
        payload: dict[str, Any] = {"choices": [choice]}
        if top is not None:
            payload["usage"] = {"total_tokens": top, "extra": "private-detail"}
        if nested is not None:
            choice["usage"] = {"total_tokens": nested, "extra": "private-detail"}
        observed["script"].append({"mode": "status", "code": 200, "payload": payload})

    result = run_native(tmp_path, base, """
import os, sqlite3
run = ResearchRun(30)
with run.bind():
    analyzer = GeminiAnalyzer()
    results = [analyzer.generate_text("market review") for _ in range(6)]
assert results == ["hello", None, None, None, None, None], results
attempts = run.attempts
assert [a.status for a in attempts] == ["ok"] + ["provider_error"] * 5
assert all(a.outbound for a in attempts)
with sqlite3.connect(os.environ["DATABASE_PATH"]) as db:
    rows = db.execute("SELECT id, call_type, normalized_total_tokens, provider_usage_json FROM llm_usage ORDER BY id").fetchall()
assert [row[0] for row in rows] == [a.usage_record_id for a in attempts]
assert all(row[1] == "market_review" for row in rows)
expected = [7, 7, 7, 7, None, 0]
assert [row[2] for row in rows] == expected, rows
assert [json.loads(row[3]) if row[3] else None for row in rows] == [
    {"total_tokens": value} if value is not None else None for value in expected
]
assert [a.usage_provided.get("total_tokens") for a in attempts] == expected
""", deployments=[
        {"model_name": "openai/fixture", "api_base": base + path, "api_key": "fixture-key"}
        for path in ("/primary", "/backup")
    ])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "fixture-key" not in result.stdout + result.stderr
    assert observed["count"] == 6
    assert all(request["path"] == "/v1/primary/chat/completions" for request in observed["requests"])
    assert all(not request["body"].get("stream") for request in observed["requests"])


# ---------------------------------------------------------------------------
# 排队取消零出站。
# ---------------------------------------------------------------------------


def test_queued_timeout_zero_outbound(tmp_path: Path, provider: tuple[str, dict[str, Any]]) -> None:
    base, observed = provider
    observed["script"] = [{"sleep": 1.2}, {}]
    result = run_native(
        tmp_path,
        base,
        f'''
import concurrent.futures, contextvars
run = ResearchRun(60)
with run.bind():
    analyzer = GeminiAnalyzer()
    ctx = contextvars.copy_context()  # 池线程不继承 contextvar，显式带入账本
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        holder = pool.submit(ctx.run, analyzer._call_litellm, "hold",
                             {{"max_tokens": 64, "temperature": 0.7, "timeout_seconds": 20}})
        deadline = time.monotonic() + 10
        while json.load(urllib.request.urlopen(base + "/state"))["count"] < 1:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        try:
            # 名额被占用：排队等待预算 0.02s 耗尽，请求必须零出站。
            analyzer._call_litellm("hello", {{"max_tokens": 64, "temperature": 0.7,
                                              "timeout_seconds": 0.02}})
            raise SystemExit("expected queue timeout")
        except Exception:
            pass
        holder.result(timeout=30)
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1  # 排队方零出站
    rows = attempt_rows(result)
    assert rows[0]["status"] == "ok" and rows[0]["outbound"] is True
    assert rows[1]["status"] == "queue_timeout"
    assert rows[1]["outbound"] is False


# ---------------------------------------------------------------------------
# 共享预算：慢失败后备用部署只剩剩余预算。
# ---------------------------------------------------------------------------


def test_slow_first_failure_leaves_only_remaining_budget_for_backup(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [
        {"sleep": 2.0, "mode": "status", "code": 500},
        {"sleep": 10.0},
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    analyzer = GeminiAnalyzer()
    start = time.monotonic()
    try:
        analyzer._call_litellm("hello", {{"max_tokens": 64, "temperature": 0.7,
                                          "timeout_seconds": 3.5}})
        raise SystemExit("expected failure")
    except Exception:
        pass
    elapsed = time.monotonic() - start
    assert elapsed < 8, elapsed  # 备用部署没有独享完整 3.5s+10s 预算
{print_attempts_expr()}''',
        deployments=[
            {"model_name": "openai/fixture", "api_base": base, "api_key": "k1"},
            {"model_name": "openai/fixture", "api_base": base, "api_key": "k2"},
        ],
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    rows = attempt_rows(result)
    assert rows[0]["outbound"] is True and rows[0]["status"] == "provider_error"
    assert rows[1]["outbound"] is True and rows[1]["status"] == "timeout"


def test_shared_budget_spans_distinct_model_aliases(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """协调者反例回归：跨别名共享单调预算——备用别名只拿剩余预算。

    LITELLM_MODEL=openai/primary + LITELLM_FALLBACK_MODELS=openai/backup，
    总预算 0.45s：primary 慢 0.3s 后 500，backup 需 0.3s 但只剩 ~0.15s——
    必须有界失败而不是以全新预算重跑备用别名。
    """
    base, observed = provider
    observed["script"] = [
        {"sleep": 0.3, "mode": "status", "code": 500},
        {"sleep": 10.0},
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    analyzer = GeminiAnalyzer()
    start = time.monotonic()
    try:
        analyzer._call_litellm("hello", {{"max_tokens": 64, "temperature": 0.7,
                                          "timeout_seconds": 0.45}})
        raise SystemExit("expected failure")
    except Exception:
        pass
    elapsed = time.monotonic() - start
    assert elapsed < 2, elapsed  # 备用别名没有独享完整 0.45s+10s 预算
{print_attempts_expr()}''',
        deployments=[
            {"model_name": "openai/primary", "api_base": base, "api_key": "k1"},
            {"model_name": "openai/backup", "api_base": base, "api_key": "k2"},
        ],
        extra_env={
            "LITELLM_MODEL": "openai/primary",
            "LITELLM_FALLBACK_MODELS": "openai/backup",
        },
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert_native_active(result)
    assert observed["count"] == 2
    rows = attempt_rows(result)
    assert rows[0]["outbound"] is True and rows[0]["status"] == "provider_error"
    assert rows[1]["outbound"] is True and rows[1]["status"] == "timeout"


def test_backup_within_remaining_budget_succeeds(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [
        {"sleep": 0.5, "mode": "status", "code": 500},
        {},
    ]
    result = run_native(
        tmp_path,
        base,
        '''
run = ResearchRun(60)
with run.bind():
    start = time.monotonic()
    text = GeminiAnalyzer().generate_text("hello")
    assert text == \'{"status":"ok"}\', text
    assert time.monotonic() - start < 6
''',
        deployments=[
            {"model_name": "openai/fixture", "api_base": base, "api_key": "k1"},
            {"model_name": "openai/fixture", "api_base": base, "api_key": "k2"},
        ],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert_native_active(result)
    assert observed["count"] == 2


# ---------------------------------------------------------------------------
# 协议边界：默认使用原生传输，不支持的部署不出站。
# ---------------------------------------------------------------------------


def test_native_is_default_without_setting(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [{}]
    result = run_native(
        tmp_path, base, 'assert GeminiAnalyzer().generate_text("hello")\n', native=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1


def test_legacy_endpoint_uses_native_transport(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [{}]
    result = run_native(
        tmp_path, base,
        'assert GeminiAnalyzer().generate_text("hello")\nassert "litellm" not in sys.modules',
        legacy=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1


def test_incomplete_line_drip_is_bounded_by_shared_deadline(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """反例回归：字节持续到达但永不形成完整 SSE 行，同样受绝对预算约束。"""
    base, observed = provider
    observed["script"] = [{"mode": "drip_raw", "interval": 0.02, "for_seconds": 30}]
    result = run_native(
        tmp_path,
        base,
        f'''
import time
run = ResearchRun(60)
with run.bind():
    analyzer = GeminiAnalyzer()
    start = time.monotonic()
    try:
        analyzer._call_litellm("hello", {{"max_tokens": 64, "temperature": 0.7,
                                          "timeout_seconds": 3.0}}, stream=True)
        raise SystemExit("expected failure")
    except Exception:
        pass
    elapsed = time.monotonic() - start
    assert elapsed < 25, elapsed  # 未完成行滴流必须有界
{print_attempts_expr()}''',
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1
    rows = attempt_rows(result)
    assert rows[0]["status"] == "timeout"
    assert rows[0]["timeout_phase"] in {"response_total", "call_budget"}


def test_ordinary_dribbled_headers_bounded_by_total_deadline(
    provider: tuple[str, dict[str, Any]],
) -> None:
    """普通路径（无 Agent 窗口）的半截响应 header 滴灌受总体预算绝对截止。

    真实回环 raw/staggered headers：不完整 header 每 60ms 一字节，httpx
    不活动超时被滴灌不断重置——只有 owning 泵消费侧的绝对单调截止能在
    配置预算内终结 header 等待，stream 与 JSON 同一行为；超时归
    ``response_total``（无比共享预算更紧的阶段窗口）；物理关闭在预算
    slack 内送达服务端（同步 send 时代 send 会拖到 header 滴灌完成）。
    """
    base, observed = provider
    observed["script"] = [
        {"mode": "drip_headers", "interval": 0.06, "for_seconds": 30},
        {"mode": "drip_headers", "interval": 0.06, "for_seconds": 30},
    ]
    from src.llm.native_transport import (
        NativeDeployment,
        NativeTimeoutError,
        NativePlan,
    )

    deployment = NativeDeployment(
        alias="fixture",
        wire_model="fixture",
        api_base=base,
        api_key="fixture-key",
    )
    for stream in (True, False):
        started = time.monotonic()
        phase = ""
        try:
            from src.llm.analysis_transport import dispatch_analysis

            response = dispatch_analysis(
                NativePlan(deployment.alias, (deployment,)), dict(
                messages=[{"role": "user", "content": "ordinary"}],
                stream=stream,
                timeout=0.45,
            ))
            if stream:
                list(response)
            raise AssertionError("expected timeout")
        except NativeTimeoutError as exc:
            phase = exc.timeout_phase
        elapsed = time.monotonic() - started
        mode = "streaming" if stream else "JSON"
        assert phase == "response_total", (mode, phase)
        assert elapsed < 0.95, (mode, elapsed)  # 预算 .45s + slack
    assert observed["count"] == 2, observed["count"]
    for _ in range(50):
        if len(observed["closes"]) == observed["count"]:
            break
        time.sleep(0.02)
    assert len(observed["closes"]) == 2, observed["closes"]
    assert all(0 < close_lag < 0.95 for close_lag in observed["closes"]), (
        observed["closes"]
    )


def test_ordinary_dribbled_headers_attempt_ledger(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """物理已接受的尝试（请求字节已完整写出）在 header 等待超时时仍记一行。

    经普通分析入口断言逐物理请求账本：出站事实成立（``outbound=True``、
    ``timeout``、``response_total``）——header 滴灌不改变既有的出站/超时
    记账契约；header 等待失败属流返回前的传输失败，走跨模型回退而不再
    对同一模型发非流式请求（单部署配置恰好一次物理请求一行）。
    """
    base, observed = provider
    observed["script"] = [{"mode": "drip_headers", "interval": 0.06, "for_seconds": 30}]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    analyzer = GeminiAnalyzer()
    try:
        analyzer._call_litellm("hello", {{"max_tokens": 64, "temperature": 0.7,
                                          "timeout_seconds": 1.0}}, stream=True)
        raise SystemExit("expected failure")
    except Exception:
        pass
{print_attempts_expr()}''',
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1
    rows = attempt_rows(result)
    assert len(rows) == 1, rows
    assert rows[0]["status"] == "timeout"
    assert rows[0]["outbound"] is True
    assert rows[0]["timeout_phase"] == "response_total"


# ---------------------------------------------------------------------------
# 渠道测试入口：原生诊断与明确拒绝。
# ---------------------------------------------------------------------------


def test_channel_test_native_transport_base_and_stream(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [
        {},  # 基础探测
        {
            "mode": "sse",
            # Probes close on the first visible token; a later usage frame may never arrive.
            "frames": [_usage_frame(), _content_frame("OK-STREAM"), _finish_frame()],
        },  # stream 能力探测
    ]
    result = run_native(
        tmp_path,
        base,
        '''
from src.services.system_config_service import SystemConfigService
result = SystemConfigService().test_llm_channel(
    name="fixture", protocol="openai", base_url=base, api_key="k-native",
    models=["fixture"], transport="native", capability_checks=["stream"],
)
assert result["success"], result
assert result["details"]["transport"] == "native", result["details"]
assert result["capability_results"]["stream"]["status"] == "passed", result
import os, sqlite3
with sqlite3.connect(os.environ["DATABASE_PATH"]) as db:
    rows = db.execute("SELECT call_type, model, total_tokens FROM llm_usage ORDER BY id").fetchall()
assert rows == [("channel_test", "channel_test", n) for n in (18, 8)], rows
''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert_native_active(result)
    assert observed["count"] == 2  # 基础探测 + stream 能力探测，都走原生边界
    assert not observed["requests"][0]["body"].get("stream")
    assert observed["requests"][1]["body"]["stream_options"] == {"include_usage": True}
    for request in observed["requests"]:
        assert request["path"] == "/v1/chat/completions"
        assert request["headers"]["Authorization"] == "Bearer k-native"


def test_channel_test_native_unsupported_protocol_rejected_sharply(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    result = run_native(
        tmp_path,
        base,
        '''
from src.services.system_config_service import SystemConfigService
result = SystemConfigService().test_llm_channel(
    name="gemini", protocol="gemini", base_url=base, api_key="k",
    models=["gemini-2.5-flash"], transport="native",
)
assert not result["success"], result
assert result["error_code"] == "unsupported_transport", result
assert "OpenAI-compatible" in result["message"], result
''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 0  # 明确拒绝，零出站


# ---------------------------------------------------------------------------
# 协议边界（进程内纯函数）：解析器、请求构造、MiniMax 剖面兼容。
# ---------------------------------------------------------------------------


def _deployment_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"model_name": e["model_name"], "litellm_params": e["litellm_params"]}
        for e in entries
    ]


def test_resolver_scopes_native_to_verified_shape() -> None:
    from src.llm.native_transport import native_block_reason, resolve_native_plan

    model_list = _deployment_entries([
        {
            "model_name": "openai/glm-5.3",
            "litellm_params": {
                "model": "openai/glm-5.3",
                "api_base": "https://gw.example/v4",
                "api_key": "k1",
            },
        },
        {
            "model_name": "openai/glm-5.3",
            "litellm_params": {
                "model": "openai/glm-5.3",
                "api_base": "https://backup.example/v4",
                "api_key": "k2",
            },
        },
    ])
    plan = resolve_native_plan("openai/glm-5.3", model_list)
    assert plan is not None
    assert [d.api_key for d in plan.deployments] == ["k1", "k2"]
    assert plan.deployments[0].wire_model == "glm-5.3"

    for params in (
        {"model": "gemini/gemini-2.5-flash", "api_key": "k"},
        {"model": "anthropic/claude-3", "api_base": "https://x", "api_key": "k"},
        {"model": "deepseek/deepseek-chat", "api_key": "k"},
        {"model": "openai/gpt-x", "api_key": "k"},  # 缺显式 api_base
        {"model": "fixture", "api_base": "https://x", "api_key": "k"},  # 裸模型
    ):
        assert native_block_reason(params) is not None, params
    # 混合别名中任一部署不兼容，整个别名不可用。
    mixed = _deployment_entries([
        {
            "model_name": "alias",
            "litellm_params": {
                "model": "openai/a",
                "api_base": "https://x",
                "api_key": "k",
            },
        },
        {
            "model_name": "alias",
            "litellm_params": {"model": "gemini/b", "api_key": "k"},
        },
    ])
    assert resolve_native_plan("alias", mixed) is None


def test_request_build_maps_entry_params_and_extra_body(provider: tuple[str, dict[str, Any]]) -> None:
    from src.llm.analysis_transport import dispatch_analysis
    from src.llm.native_transport import NativeDeployment, NativePlan

    base, observed = provider

    deployment = NativeDeployment(
        alias="openai/glm-5.3",
        wire_model="glm-5.3",
        api_base=base,
        api_key="k-secret",
        extra_headers={"X-Fixture-Trace": "1"},
        entry_params={
            "reasoning_effort": "high",
            "extra_body": {"chat_template_kwargs": {"enable_thinking": True}},
        },
    )
    dispatch_analysis(
        NativePlan(deployment.alias, (deployment,)),
        {
            "model": "openai/glm-5.3",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 128,
            "temperature": 0.3,
            "timeout": 12.0,  # litellm 专属，不外发
            "extra_body": {"thinking": {"type": "enabled"}},
        },
    )
    [request] = observed["requests"]
    assert request["path"] == "/v1/chat/completions"
    headers, body = request["headers"], request["body"]
    assert headers["Authorization"] == "Bearer k-secret"
    assert headers["X-Fixture-Trace"] == "1"
    assert body["model"] == "glm-5.3"
    assert body["reasoning_effort"] == "high"
    assert body["chat_template_kwargs"] == {"enable_thinking": True}
    assert body["thinking"] == {"type": "enabled"}  # 调用级 extra_body 覆盖部署级
    assert "timeout" not in body
    assert "api_key" not in json.dumps(body)

    # Kimi 形态：allowed_openai_params 放行 reasoning_effort。
    kimi = NativeDeployment(
        alias="openai/k3.1-pro",
        wire_model="k3.1-pro",
        api_base=base,
        api_key="k",
        entry_params={
            "reasoning_effort": "low",
            "allowed_openai_params": ["reasoning_effort"],
        },
    )
    dispatch_analysis(NativePlan(kimi.alias, (kimi,)), {"messages": [], "temperature": 0.2})
    kimi_body = observed["requests"][1]["body"]
    assert kimi_body["reasoning_effort"] == "low"

    # allowed_openai_params 未放行 → 不外发。
    gated = NativeDeployment(
        alias="openai/x",
        wire_model="x",
        api_base=base,
        api_key="k",
        entry_params={"reasoning_effort": "high", "allowed_openai_params": ["top_p"]},
    )
    dispatch_analysis(NativePlan(gated.alias, (gated,)), {"messages": []})
    assert observed["count"] == 3
    gated_body = observed["requests"][2]["body"]
    assert "reasoning_effort" not in gated_body


def test_minimax_profile_semantics_preserved_through_native_build(provider: tuple[str, dict[str, Any]]) -> None:
    """MiniMax-M3.1-Flash 的 reasoning/温度语义经原生构造保持不变。"""
    from src.llm.generation_params import apply_minimax_reasoning_params
    from src.llm.analysis_transport import dispatch_analysis
    from src.llm.native_transport import NativeDeployment, NativePlan

    base, observed = provider

    deployment = NativeDeployment(
        alias="openai/MiniMax-M3.1-Flash",
        wire_model="MiniMax-M3.1-Flash",
        api_base=base,
        api_key="k",
    )
    call_kwargs = apply_minimax_reasoning_params(
        {
            "model": "openai/MiniMax-M3.1-Flash",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 256,
            "temperature": 0.2,
        },
        ["openai/MiniMax-M3.1-Flash"],
        "low",
    )
    dispatch_analysis(NativePlan(deployment.alias, (deployment,)), call_kwargs)
    [request] = observed["requests"]
    body = request["body"]
    # 与 LiteLLM openai 兼容路径一致：extra_body 顶层合并进请求体。
    assert body["thinking"] == {"type": "adaptive"}
    assert body["reasoning_effort"] == "low"
    assert body["temperature"] == 0.2


def test_legacy_openai_model_default_uses_minimax_m31_flash() -> None:
    from src.config import Config

    assert Config().openai_model == "MiniMax-M3.1-Flash"


@pytest.mark.parametrize(
    ("model", "expected_effort"),
    [
        ("openai/MiniMax-M3.1-Flash", "low"),
        ("openai/glm-5.3", None),
    ],
)
def test_analyzer_dispatch_applies_reasoning_only_to_minimax_m31(
    model: str,
    expected_effort: str | None,
    provider: tuple[str, dict[str, Any]],
    tmp_path: Path,
) -> None:
    base, observed = provider
    result = run_native(
        tmp_path, base, 'assert GeminiAnalyzer().generate_text("fixture")',
        deployments=[{"model_name": model, "api_base": base, "api_key": "fixture-key"}],
        extra_env={"LITELLM_MODEL": model, "MINIMAX_REASONING_EFFORT": "low"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    [request] = observed["requests"]
    body = request["body"]
    assert body.get("reasoning_effort") == expected_effort
    assert body.get("thinking") == ({"type": "adaptive"} if expected_effort else None)


# ---------------------------------------------------------------------------
# 复核回归：结构化部分交付的完整覆盖（工具 delta / 超时 / 无 attempt 直通）。
# ---------------------------------------------------------------------------


def _tool_call_frame(name: str = "echo", arguments: str = '{"text":"ok"}') -> dict[str, Any]:
    return {
        "id": "fixture",
        "object": "chat.completion.chunk",
        "model": "fixture",
        "choices": [
            {
                "index": 0,
                "delta": {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": name, "arguments": arguments},
                        }
                    ]
                },
                "finish_reason": None,
            }
        ],
    }


def test_tool_only_delta_then_eof_signals_structured_partial(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """仅交付工具 delta 后断流：结构化部分交付 + truncated，零内部重试。

    修复前只统计文本字符：tool-only 流 EOF 被当普通完成，调用方会重放已
    交付的工具调用（#185 的 runner 迁移依赖该信号区分）。
    """
    base, observed = provider
    observed["script"] = [
        {"mode": "sse_then_drop", "frames": [_tool_call_frame()]},
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    analyzer = GeminiAnalyzer()
    stream = analyzer._dispatch_litellm_completion(
        "openai/fixture",
        {{"model": "openai/fixture", "messages": [{{"role": "user", "content": "hi"}}],
          "max_tokens": 64, "timeout": 10.0, "temperature": 0.7, "stream": True}},
        config=analyzer._get_runtime_config(),
    )
    first = next(iter(stream))
    assert first["choices"][0]["delta"]["tool_calls"], first  # 调用方已收到工具 delta
    try:
        for _ in stream:
            pass
        raise SystemExit("expected partial delivery error")
    except Exception as exc:
        from src.llm.native_transport import NativePartialDeliveryError
        assert isinstance(exc, NativePartialDeliveryError), (type(exc), exc)
        assert exc.delivered_tool_calls is True
        assert exc.delivered_chars == 0
        # Connection: close 的服务器断开在 HTTP 层是干净 EOF。
        assert exc.cause == "eof_without_terminal", exc.cause
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1  # 已交付调用零内部重试
    rows = attempt_rows(result)
    assert rows[0]["status"] == "truncated"
    assert rows[0]["outbound"] is True


def test_timeout_after_delivered_text_signals_partial_with_cause(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """已交付文本后共享预算耗尽：结构化 partial（cause=timeout），非普通超时。

    修复前已交付文本后的超时以 plain timeout 抛出，交付事实丢失；现在
    cause/phase/交付计数随异常携带，且预算耗尽后非流回退零出站。
    """
    base, observed = provider
    observed["script"] = [
        {
            "mode": "sse_then_drip",
            "frames": [_content_frame("VISIBLE-TEXT")],
            "interval": 0.02,
            "for_seconds": 30,
        }
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    analyzer = GeminiAnalyzer()
    start = time.monotonic()
    stream = analyzer._dispatch_litellm_completion(
        "openai/fixture",
        {{"model": "openai/fixture", "messages": [{{"role": "user", "content": "hi"}}],
          "max_tokens": 64, "timeout": 3.0, "temperature": 0.7, "stream": True}},
        config=analyzer._get_runtime_config(),
    )
    first = next(iter(stream))
    assert first["choices"][0]["delta"]["content"] == "VISIBLE-TEXT", first
    try:
        for _ in stream:
            pass
        raise SystemExit("expected partial delivery error")
    except Exception as exc:
        from src.llm.native_transport import NativePartialDeliveryError
        assert isinstance(exc, NativePartialDeliveryError), (type(exc), exc)
        assert exc.delivered_chars > 0
        assert exc.cause == "timeout", exc.cause
        assert exc.timeout_phase == "response_total", exc.timeout_phase
    assert time.monotonic() - start < 25
{print_attempts_expr()}''',
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1  # 已交付后的预算耗尽不再开第二个物理请求
    rows = attempt_rows(result)
    assert rows[0]["status"] == "truncated"
    assert rows[0]["timeout_phase"] == "response_total"
    assert rows[0]["outbound"] is True


def test_direct_native_stream_partial_independent_of_attempt(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """无关联 attempt 的直通消费：已交付内容的 abrupt EOF 同样结构化上报。"""
    base, observed = provider
    observed["script"] = [
        {"mode": "sse_then_drop", "frames": [_content_frame("DIRECT-VISIBLE")]},
    ]
    result = run_native(
        tmp_path,
        base,
        '''
from src.llm.native_transport import (
    NativeDeployment,
    NativePartialDeliveryError,
    NativePlan,
)
deployment = NativeDeployment(
    alias="openai/fixture",
    wire_model="fixture",
    api_base=base,
    api_key="direct-key",
)
from src.llm.analysis_transport import _send, resolve_analysis_deployments
[entry] = resolve_analysis_deployments(NativePlan(deployment.alias, (deployment,)))
stream = _send(
    entry,
    messages=[{"role": "user", "content": "hi"}],
    max_tokens=32,
    stream=True,
    timeout=10.0,
)
assert stream._attempt is None
first = next(iter(stream))
assert first["choices"][0]["delta"]["content"] == "DIRECT-VISIBLE", first
try:
    for _ in stream:
        pass
    raise SystemExit("expected partial delivery error")
except NativePartialDeliveryError as exc:
    assert exc.delivered_chars > 0
    assert exc.cause == "eof_without_terminal", exc.cause
''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1


# ---------------------------------------------------------------------------
# 复核回归：终结裁定收敛 _LimitedStream + 用量及时采纳与估算边界。
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("late_stop", [False, True])
def test_finish_length_natural_end_marks_truncated_not_ok(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], late_stop: bool
) -> None:
    """finish_reason=length 的自然完成是供应商截断，不是 ok。"""
    base, observed = provider
    frames = [_content_frame("_" + "文" * 250), _finish_frame("length")]
    if late_stop:
        frames.append(_finish_frame("stop"))
    observed["script"] = [{"mode": "sse", "frames": [*frames, _usage_frame()]}]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    text, _model, usage = GeminiAnalyzer()._call_litellm(
        "hello", {{"max_tokens": 64, "temperature": 0.7}}, stream=True
    )
    assert text, text
    assert usage.get("total_tokens") == 8, usage
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    rows = attempt_rows(result)
    assert rows[0]["status"] == "truncated"
    assert rows[0]["finish_reason"] == "length"
    assert rows[0]["usage_presence"] == "provided"
    assert rows[0]["usage_provided"]["total_tokens"] == 8


def test_choice_level_usage_adopted_kimi_shape(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """usage 尾帧在 choice 上（当前 Kimi 形态）：attempt 采纳 + 不落估算。"""
    base, observed = provider
    kimi_usage_frame = {
        "id": "fixture",
        "object": "chat.completion.chunk",
        "model": "fixture",
        "choices": [
            {
                "index": 0,
                "delta": {},
                "finish_reason": "stop",
                "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
            }
        ],
    }
    observed["script"] = [
        {
            "mode": "sse",
            "frames": [_content_frame("_" + "数" * 250), kimi_usage_frame],
        }
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    _text, _model, usage = GeminiAnalyzer()._call_litellm(
        "hello", {{"max_tokens": 64, "temperature": 0.7}}, stream=True
    )
    assert usage.get("total_tokens") == 18, usage
    assert "usage_source" not in usage, usage  # 不允许估算覆盖
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    rows = attempt_rows(result)
    assert rows[0]["usage_presence"] == "provided"
    assert rows[0]["usage_provided"]["total_tokens"] == 18


def test_stream_explicit_zero_not_estimated_absent_estimated(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """流式：供应商显式零用量保持零；真缺席才走既有估算器。"""
    base, observed = provider
    zero_usage_frame = {
        "id": "fixture",
        "object": "chat.completion.chunk",
        "model": "fixture",
        "choices": [],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }
    observed["script"] = [
        {
            "mode": "sse",
            "frames": [_content_frame("_" + "零" * 250), _finish_frame(), zero_usage_frame],
        },
        {"mode": "sse", "frames": [_content_frame("_" + "缺" * 250), _finish_frame()]},
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    _t1, _m1, zero_usage = GeminiAnalyzer()._call_litellm(
        "zero", {{"max_tokens": 64, "temperature": 0.7}}, stream=True
    )
    assert zero_usage.get("total_tokens") == 0, zero_usage
    assert "usage_source" not in zero_usage, zero_usage  # 显式零不被估算覆盖
    _t2, _m2, absent_usage = GeminiAnalyzer()._call_litellm(
        "absent", {{"max_tokens": 64, "temperature": 0.7}}, stream=True
    )
    assert absent_usage.get("usage_source") == "estimated_from_chars", absent_usage
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    rows = attempt_rows(result)
    assert rows[0]["usage_presence"] == "provided"
    assert rows[0]["usage_provided"]["total_tokens"] == 0
    assert rows[1]["usage_presence"] == "absent"


def test_native_cancellation_precedence_over_truncation(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """owning-run 取消优先于 finish_reason=length 的截断裁定。"""
    base, observed = provider
    observed["script"] = [
        {
            "mode": "sse",
            "frames": [_content_frame("_" + "裁" * 120), _finish_frame("length"), _usage_frame()],
        }
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    analyzer = GeminiAnalyzer()
    stream = analyzer._dispatch_litellm_completion(
        "openai/fixture",
        {{"model": "openai/fixture", "messages": [{{"role": "user", "content": "hi"}}],
          "max_tokens": 64, "timeout": 10.0, "temperature": 0.7, "stream": True}},
        config=analyzer._get_runtime_config(),
    )
    iterator = iter(stream)
    first = next(iterator)
    assert first is not None
    run.stop("cancelled")  # 消费完成前 owning-run 显式取消
    try:
        for _ in iterator:
            pass
    except Exception:
        pass
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    rows = attempt_rows(result)
    assert rows[0]["status"] == "cancelled_in_flight"
    assert rows[0]["outbound"] is True
    assert rows[0]["usage_presence"] == "provided"  # 取消不丢已观测用量


# ---------------------------------------------------------------------------
# 复核回归：网关 query 保留、单一 Authorization 与 httpx 日志脱敏。
# ---------------------------------------------------------------------------


def test_gateway_query_base_keeps_query_and_single_override_auth(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """api_base 带 gateway query：path 正确拼接、query 保留、恰一个 Authorization。"""
    base, observed = provider
    observed["script"] = [{}]
    result = run_native(
        tmp_path,
        base,
        '''
run = ResearchRun(60)
with run.bind():
    text = GeminiAnalyzer().generate_text("hello")
    assert text == \'{"status":"ok"}\', text
''',
        deployments=[
            {
                "model_name": "openai/fixture",
                "api_base": f"{base}?key=sentinel-cred",
                "api_key": "canonical-key",
                "extra_headers": "{authorization: 'Bearer override-key'}",
            }
        ],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert_native_active(result)
    request = observed["requests"][0]
    # query 语义保留在请求上，path 正确接到 /chat/completions。
    assert request["path"] == "/v1/chat/completions?key=sentinel-cred", request["path"]
    # 大小写不敏感合并：小写 authorization 覆盖规范头，恰好一个有效值。
    assert request["auth_values"] == ["Bearer override-key"], request["auth_values"]


def test_build_chat_completions_url_trailing_slash_and_query() -> None:
    """显式 completion 路径（含尾部斜杠形态）不重复追加后缀；query 原样保留。"""
    from src.llm.native_transport import build_chat_completions_url

    assert (
        build_chat_completions_url("https://gw/v1?key=k")
        == "https://gw/v1/chat/completions?key=k"
    )
    assert (
        build_chat_completions_url("https://gw/v1/chat/completions?key=k")
        == "https://gw/v1/chat/completions?key=k"
    )
    assert (
        build_chat_completions_url("https://gw/v1/chat/completions/?key=k")
        == "https://gw/v1/chat/completions?key=k"
    )
    assert (
        build_chat_completions_url("https://gw/v1/")
        == "https://gw/v1/chat/completions"
    )
    assert build_chat_completions_url("https://gw") == "https://gw/chat/completions"
    assert (
        build_chat_completions_url("https://gw/v1/chat/completions/")
        == "https://gw/v1/chat/completions"
    )


def test_httpx_info_log_redacts_configured_query(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """httpx INFO 请求行的配置网关 query 被脱敏，sentinel 不落服务日志。

    参数名取中性形态（litellm 的全局 secret regex 不识别），query 值带
    空格：normalized URL 会把它编码成 ``%20``。真实应用里 litellm import
    时给 httpx logger 装了 ``SecretRedactionFilter``，它会把 record.args
    塌缩进 msg——本模块脱敏 filter 必须排在它之前执行。正证明两端都读
    实物——回环 wire 收到编码后的原始 query（语义保留），HTTPX INFO
    记录里既无原文也无编码形态的 sentinel，且本模块 filter 位于最前。
    """
    base, observed = provider
    observed["script"] = [{}]
    result = run_native(
        tmp_path,
        base,
        '''
import logging
records: list[str] = []

class _Capture(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            records.append(record.getMessage())
        except Exception:
            pass

from src.llm.native_transport import _SensitiveUrlLogFilter
httpx_logger = logging.getLogger("httpx")
httpx_logger.setLevel(logging.INFO)
httpx_logger.addHandler(_Capture(level=logging.INFO))
run = ResearchRun(60)
with run.bind():
    text = GeminiAnalyzer().generate_text("hello")
    assert text == \'{"status":"ok"}\', text
assert isinstance(
    httpx_logger.filters[0], _SensitiveUrlLogFilter
), httpx_logger.filters  # 排在 litellm SecretRedactionFilter 之前
body = "\\n".join(records)
assert "HTTP Request" in body, body[:400]  # 真实请求行确实被记录
assert "sentinel-value" not in body, body[:400]  # 原文/编码形态都不落日志
assert "<redacted-query>" in body, body[:400]  # 本模块脱敏确实发生
''',
        deployments=[
            {
                "model_name": "openai/fixture",
                "api_base": f"{base}?ref=sentinel-value token",
                "api_key": "fixture-key",
            }
        ],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert_native_active(result)
    assert observed["count"] == 1
    # 正证明：网关 query 语义原样保留在真实 wire 上（空格编码为 %20）。
    assert (
        observed["requests"][0]["path"]
        == "/v1/chat/completions?ref=sentinel-value%20token"
    ), observed["requests"][0]["path"]


def test_sensitive_url_log_filter_redacts_url_args_without_substring_match() -> None:
    """send 作用域内 URL 参数无条件脱敏；不依赖原文子串匹配。

    httpx 以 ``httpx.URL`` 对象作为请求行日志参数，normalized 文本会把
    空格编码成 ``%20``——原文 marker 比对必漏（本次修复的缺陷）。过滤
    器必须对 URL 类型参数直接去 query/userinfo；作用域外的记录不受影响。
    """
    import logging

    import httpx

    from src.llm.native_transport import (
        _native_send_redact,
        _SensitiveUrlLogFilter,
    )

    url_filter = _SensitiveUrlLogFilter()
    template = 'HTTP Request: %s %s "%s %d %s"'

    def _record(u: Any) -> logging.LogRecord:
        return logging.LogRecord(
            "httpx",
            logging.INFO,
            "p",
            1,
            template,
            ("POST", u, "HTTP/1.1", 200, "OK"),
            None,
        )

    # 编码形态的 query（%20）：修复前子串匹配漏掉的形态。
    encoded = httpx.URL("https://gw.example/v1/chat/completions?key=QUERY%20SENTINEL")
    token = _native_send_redact.set(True)
    try:
        in_scope = encoded
        record = _record(in_scope)
        assert url_filter.filter(record) is True
        message = record.getMessage()
        assert "QUERY%20SENTINEL" not in message and "QUERY SENTINEL" not in message, message
        assert "<redacted-query>" in message, message
        assert "https://gw.example/v1/chat/completions" in message, message
        # userinfo 形态同样无条件脱敏。
        userinfo_record = _record(httpx.URL("https://user:pw@gw.example/v1/chat/completions"))
        assert url_filter.filter(userinfo_record) is True
        assert "user:pw@" not in userinfo_record.getMessage()
    finally:
        _native_send_redact.reset(token)
    # 作用域外：无关 httpx 活动的日志行为保持不变。
    outside = _record(encoded)
    assert url_filter.filter(outside) is True
    assert "QUERY%20SENTINEL" in outside.getMessage()


# ---------------------------------------------------------------------------
# 复核回归：普通分析入口逐物理请求记账（失败主用量不丢、winner 不重复）。
# ---------------------------------------------------------------------------


_ORDINARY_REPORT_PAYLOAD = {
    "stock_name": "候选验收样本",
    "sentiment_score": 53,
    "trend_prediction": "震荡",
    "operation_advice": "观望",
    "decision_type": "hold",
    "confidence_level": "中",
    "analysis_summary": "候选联动的本机验收报告。数据为确定性合成回放。",
    "risk_warning": "合成回放，不用于投资。",
    "dashboard": {
        "core_conclusion": {
            "one_sentence": "候选联动的本机验收报告",
            "time_sensitivity": "本机回放",
        },
        "battle_plan": {"sniper_points": {"stop_loss": "仅作验收演示"}},
        "intelligence": {"risk_alerts": ["数据为合成样本"]},
    },
}


def test_ordinary_report_entry_persists_failed_primary_and_backup_usage(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """正常 analyze 入口：503 主(已知5) + SSE 备(已知18) 各一行，winner 不重复。

    修复前普通入口只持久化 winner（备用 18），失败主已报的 5 完全丢失；
    现在每个物理 attempt 的已知用量各写一行审计事实（含 stock_code 与
    消息指纹），winner 不再写第二行。
    """
    base, observed = provider
    rejection = {
        "error": {"message": "Controlled primary rejection"},
        "usage": {"prompt_tokens": 5, "completion_tokens": 0, "total_tokens": 5},
    }
    report_text = json.dumps(_ORDINARY_REPORT_PAYLOAD, ensure_ascii=False)
    half = len(report_text) // 2
    observed["script"] = [
        {"mode": "status", "code": 503, "payload": rejection},
        {
            "mode": "sse",
            "frames": [
                _content_frame(report_text[:half]),
                _content_frame(report_text[half:]),
                _finish_frame(),
                _usage_frame(),
            ],
        },
    ]
    result = run_native(
        tmp_path,
        base,
        '''
run = ResearchRun(60)
with run.bind():
    result = GeminiAnalyzer().analyze(
        {"code": "600002", "stock_name": "候选验收样本"},
        news_context=None,
    )
    assert result.success, result.error_message
import sqlite3, os
conn = sqlite3.connect(os.environ["DATABASE_PATH"])
rows = conn.execute(
    "SELECT call_type, model, stock_code, prompt_tokens, completion_tokens,"
    " total_tokens, messages_hmac FROM llm_usage ORDER BY id"
).fetchall()
print("USAGE-ROWS:" + json.dumps(rows))
''',
        deployments=[
            {"model_name": "openai/primary", "api_base": base, "api_key": "k1"},
            {"model_name": "openai/backup", "api_base": base, "api_key": "k2"},
        ],
        extra_env={
            "LITELLM_MODEL": "openai/primary",
            "LITELLM_FALLBACK_MODELS": "openai/backup",
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert_native_active(result)
    assert observed["count"] == 2  # 两个物理出站：503 主 + SSE 备
    lines = [line for line in result.stdout.splitlines() if line.startswith("USAGE-ROWS:")]
    assert lines, result.stdout[-2000:]
    usage_rows = json.loads(lines[-1][len("USAGE-ROWS:"):])
    assert len(usage_rows) == 2, usage_rows  # 恰两行：失败主 + winner，无重复
    primary_row, backup_row = usage_rows
    assert primary_row[0] == "analysis" and primary_row[1] == "openai/primary"
    assert primary_row[2] == "600002"  # 失败 attempt 也保留 stock 归属
    assert primary_row[3:6] == [5, 0, 5]
    assert primary_row[6]  # 消息指纹与 legacy winner 行一致地保留
    assert backup_row[0] == "analysis" and backup_row[1] == "openai/backup"
    assert backup_row[2] == "600002"
    assert backup_row[3:6] == [5, 3, 8]  # SSE 尾帧 _usage_frame 的用量
    assert backup_row[6]


def test_ordinary_report_entry_audits_outbound_without_usage(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """普通 analyze 入口：503 缺报主 + 已知备用 = 每物理出站一行审计。

    修复前供应商未报用量的失败主不写审计行（2 物理出站仅 1 行）；现在
    出站 attempt 终态补一行未知事实：numeric 兼容列保持既有表示（0），
    normalized 列 NULL 且 cache_observation=no_usage，与显式已知零可区分；
    stock 归属与消息指纹保留。备用 api_base 用尾斜杠显式 completion 路径，
    wire 上不出现重复后缀（URL 归一回归的真实 wire 断言）。
    """
    base, observed = provider
    no_usage_rejection = {"error": {"message": "Controlled 503 without usage"}}
    report_text = json.dumps(_ORDINARY_REPORT_PAYLOAD, ensure_ascii=False)
    half = len(report_text) // 2
    observed["script"] = [
        {"mode": "status", "code": 503, "payload": no_usage_rejection},
        {
            "mode": "sse",
            "frames": [
                _content_frame(report_text[:half]),
                _content_frame(report_text[half:]),
                _finish_frame(),
                _usage_frame(),
            ],
        },
    ]
    result = run_native(
        tmp_path,
        base,
        '''
run = ResearchRun(60)
with run.bind():
    result = GeminiAnalyzer().analyze(
        {"code": "600002", "stock_name": "候选验收样本"},
        news_context=None,
    )
    assert result.success, result.error_message
import sqlite3, os
conn = sqlite3.connect(os.environ["DATABASE_PATH"])
rows = conn.execute(
    "SELECT call_type, model, stock_code, prompt_tokens, completion_tokens,"
    " total_tokens, normalized_total_tokens, cache_observation, messages_hmac"
    " FROM llm_usage ORDER BY id"
).fetchall()
print("USAGE-ROWS:" + json.dumps(rows))
''',
        deployments=[
            {"model_name": "openai/primary", "api_base": base, "api_key": "k1"},
            {
                "model_name": "openai/backup",
                "api_base": f"{base}/chat/completions/",
                "api_key": "k2",
            },
        ],
        extra_env={
            "LITELLM_MODEL": "openai/primary",
            "LITELLM_FALLBACK_MODELS": "openai/backup",
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert_native_active(result)
    assert observed["count"] == 2  # 两个物理出站：503 缺报主 + SSE 备
    # 尾斜杠显式路径归一：path 恰好一个 /chat/completions，无重复后缀。
    assert observed["requests"][0]["path"] == "/v1/chat/completions"
    assert observed["requests"][1]["path"] == "/v1/chat/completions", (
        observed["requests"][1]["path"]
    )
    lines = [line for line in result.stdout.splitlines() if line.startswith("USAGE-ROWS:")]
    assert lines, result.stdout[-2000:]
    usage_rows = json.loads(lines[-1][len("USAGE-ROWS:"):])
    assert len(usage_rows) == 2, usage_rows  # 每物理出站一行，缺报也有一行
    primary_row, backup_row = usage_rows
    # 缺报主：未知审计行——兼容列 0、normalized NULL、no_usage 与已知零区分。
    assert primary_row[0] == "analysis" and primary_row[1] == "openai/primary"
    assert primary_row[2] == "600002"
    assert primary_row[3:6] == [0, 0, 0]
    assert primary_row[6] is None
    assert primary_row[7] == "no_usage"
    assert primary_row[8]  # 消息指纹保留
    # 已知备用：known 行不受影响。
    assert backup_row[0] == "analysis" and backup_row[1] == "openai/backup"
    assert backup_row[2] == "600002"
    assert backup_row[3:6] == [5, 3, 8]
    assert backup_row[6] == 8
    assert backup_row[8]


def test_queued_explicit_cancel_zero_outbound(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """排队等待中 owning-run 显式取消：零出站 + stopped_pre_outbound。"""
    base, observed = provider
    observed["script"] = [{"sleep": 1.2}, {}]
    result = run_native(
        tmp_path,
        base,
        f'''
import concurrent.futures, contextvars, threading
run = ResearchRun(60)
with run.bind():
    analyzer = GeminiAnalyzer()
    ctx = contextvars.copy_context()  # 池线程不继承 contextvar，显式带入账本
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        holder = pool.submit(ctx.run, analyzer._call_litellm, "hold",
                             {{"max_tokens": 64, "temperature": 0.7, "timeout_seconds": 20}})
        deadline = time.monotonic() + 10
        while json.load(urllib.request.urlopen(base + "/state"))["count"] < 1:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        def cancel_once():
            time.sleep(0.3)
            run.stop("cancelled")
        threading.Thread(target=cancel_once, daemon=True).start()
        try:
            analyzer._call_litellm("hello", {{"max_tokens": 64, "temperature": 0.7,
                                              "timeout_seconds": 10}})
            raise SystemExit("expected user cancel")
        except Exception as exc:
            # 模型循环把取消并入 fallback 汇总；取消语义必须保留在错误链上。
            assert "用户已取消" in str(exc), (type(exc), exc)
        holder.result(timeout=30)
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1  # 排队方零出站
    rows = attempt_rows(result)
    # holder 出站后在取消生效前完成：captured-run 取消语义优先于 ok。
    assert rows[0]["status"] == "cancelled_in_flight"
    assert rows[0]["outbound"] is True
    assert rows[1]["status"] == "stopped_pre_outbound"
    assert rows[1]["outbound"] is False


# ---------------------------------------------------------------------------
# 复核回归：隐式跟随生效配置的渠道探测走真实有效路由并标注。
# ---------------------------------------------------------------------------


def test_implicit_native_settings_unsupported_draft_rejected_before_send(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """全局 native 但草稿形态不被原生接管：请求前明确拒绝。"""
    base, observed = provider
    observed["script"] = [{}]
    result = run_native(
        tmp_path,
        base,
        '''
from src.services.system_config_service import SystemConfigService
result = SystemConfigService().test_llm_channel(
    name="fixture", protocol="openai", base_url=base, api_key="k-implicit",
    models=["deepseek/deepseek-chat"], transport=None,
)
assert not result["success"], result
assert "deepseek/" in str(result)
''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 0


def test_explicit_native_transport_native_deployment_repr_safe() -> None:
    """凭据与可能携带凭据头的字段不在 dataclass repr 中暴露。

    api_base 本身可能携带网关凭据（query 或 userinfo）：Deployment 与
    Plan 两级 repr 都不得暴露。
    """
    from src.llm.native_transport import NativeDeployment, NativePlan

    deployment = NativeDeployment(
        alias="openai/fixture",
        wire_model="fixture",
        api_base="https://gw.example/v1?key=query-secret&x=y",
        api_key="secret-value",
        extra_headers={"Authorization": "Bearer secret-value"},
        entry_params={
            "api_key": "secret-value",
            "api_base": "https://userinfo-secret@gw.example/v1",
        },
    )
    plan = NativePlan(alias="openai/fixture", deployments=(deployment,))
    rendered = repr(deployment) + repr(plan)
    assert "secret-value" not in rendered, rendered
    assert "query-secret" not in rendered, rendered
    assert "userinfo-secret" not in rendered, rendered


def test_default_mode_ordinary_entry_keeps_single_winner_row(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """默认（非 opt-in）模式：普通入口持久化行为与修复前完全一致。"""
    base, observed = provider
    report_text = json.dumps(_ORDINARY_REPORT_PAYLOAD, ensure_ascii=False)
    half = len(report_text) // 2
    observed["script"] = [
        {
            "mode": "sse",
            "frames": [
                _content_frame(report_text[:half]),
                _content_frame(report_text[half:]),
                _finish_frame(),
                _usage_frame(),
            ],
        }
    ]
    result = run_native(
        tmp_path,
        base,
        '''
run = ResearchRun(60)
with run.bind():
    result = GeminiAnalyzer().analyze(
        {"code": "600002", "stock_name": "候选验收样本"},
        news_context=None,
    )
    assert result.success, result.error_message
import sqlite3, os
conn = sqlite3.connect(os.environ["DATABASE_PATH"])
rows = conn.execute(
    "SELECT call_type, model, stock_code, prompt_tokens, completion_tokens,"
    " total_tokens FROM llm_usage ORDER BY id"
).fetchall()
print("USAGE-ROWS:" + json.dumps(rows))
''',
        native=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1
    lines = [line for line in result.stdout.splitlines() if line.startswith("USAGE-ROWS:")]
    assert lines, result.stdout[-2000:]
    usage_rows = json.loads(lines[-1][len("USAGE-ROWS:"):])
    # 默认模式恰一行 legacy winner 持久化：无逐 attempt 审计行。
    assert len(usage_rows) == 1, usage_rows
    assert usage_rows[0][0] == "analysis"
    assert usage_rows[0][2] == "600002"


@pytest.mark.parametrize(
    "gate_target",
    ["persist", "publication"],
    ids=["persist-in-flight", "publication-mid-sanitized"],
)
def test_stream_finalize_and_close_race_writes_single_usage_row(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], gate_target: str
) -> None:
    """流终结采纳与并发早关的两个竞争交错：一次物理请求恰好一行已知用量。

    普通分析器泵线程消费流、消费方主线程 close（analyzer 流消费 finally）。
    已知用量的「发布」（presence + sanitized payload）与「持久化审计」必须
    是同一个临界区——否则并发 close 在窗口内写未知行并占住 usage_record_id，
    读者之后无法纠正，一行 (NULL/no_usage) 取代了 (3/known)。两个交错各自
    用闸门固定：

    - persist-in-flight：首写已进真实 persist 入口仍被扣住（写库进行中）；
      无首写守卫临界区的构建上 close 越过守卫写第二行独立记录。
    - publication-mid-sanitized：闸门扣在 sanitized_provider_usage 上
      （presence 已 provided、payload 未赋值的发布中间态）；close 看到
      provided + 空 payload，走未知行分支抢先占住 row id，读者放行后
      首写守卫直接跳过——已知用量永久丢失。

    两条 case 共用同一事件链显式驱动：读者先卡进窗口（usage 尾帧已
    观察、发布进行中）才启动 closer；closer 到达审计入口（未修复构建
    上确定事件；修复后被持久化锁挡住、退化为有界等待）并在闸门仍扣住
    时先行收敛，然后才放行闸门——红绿判定只落在最终 SQLite 行与账本
    事实上。
    """
    base, observed = provider
    observed["script"] = [
        {
            "mode": "sse",
            "frames": [
                _content_frame("race-probe"),
                _finish_frame(),
                _usage_frame(
                    usage={"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}
                ),
            ],
        }
    ]
    result = run_native(
        tmp_path,
        base,
        '''
import json as _json, os, sqlite3, threading
import src.storage as storage
import src.llm.usage as usage_mod
import src.llm.concurrency as concurrency_mod
from src.core.research_run import ResearchRun
from src.analyzer import GeminiAnalyzer
from src.llm.attempt import ENTRY_ANALYSIS, attempt_scope

gate_entered = threading.Event()
gate_release = threading.Event()
audit_entered = threading.Event()
audit_release = threading.Event()
closer_handle = []

real_audit = concurrency_mod._persist_attempt_audit
def gated_audit(attempt):
    # 只扣住 closer 线程：读者的持久化在 gated DB 之前就进入审计入口，
    # 不作为 closer 到达信号。
    if closer_handle and threading.current_thread() is closer_handle[0]:
        audit_entered.set()
        audit_release.wait(30)
    return real_audit(attempt)
concurrency_mod._persist_attempt_audit = gated_audit

if "__GATE__" == "persist":
    real_gate_call = storage.persist_llm_usage
    def gated_first(usage, model, **kw):
        # 扣住第一次真实 persist（等效首写进行中的现场）。
        if gate_entered.is_set():
            return real_gate_call(usage, model, **kw)
        gate_entered.set()
        gate_release.wait(30)
        return real_gate_call(usage, model, **kw)
    storage.persist_llm_usage = gated_first
else:
    real_gate_call = usage_mod.sanitized_provider_usage
    def gated_first(raw):
        # 扣住发布中间态：presence 已 provided、payload 未赋值。
        if gate_entered.is_set():
            return real_gate_call(raw)
        gate_entered.set()
        gate_release.wait(30)
        return real_gate_call(raw)
    usage_mod.sanitized_provider_usage = gated_first

run = ResearchRun(60)
with run.bind(), attempt_scope(ENTRY_ANALYSIS, "race_regression", stock_code="600002"):
    analyzer = GeminiAnalyzer()
    stream = analyzer._dispatch_litellm_completion(
        "openai/fixture",
        {"model": "openai/fixture", "messages": [{"role": "user", "content": "hi"}],
         "max_tokens": 64, "timeout": 10.0, "temperature": 0.7, "stream": True},
        config=analyzer._get_runtime_config(),
    )

    def reader() -> None:
        for _ in stream:
            pass

    pump = threading.Thread(target=reader, name="race-reader", daemon=True)
    pump.start()
    # 读者先卡进窗口（usage 尾帧已观察、发布进行中）才启动 closer：
    # close 不得先于 tail 观察，否则未知行是合法结果而非竞争反例。
    assert gate_entered.wait(20), "gated call never entered"
    guard_done = threading.Event()

    def closer() -> None:
        closer_handle.append(threading.current_thread())
        stream.close()
        guard_done.set()

    guard = threading.Thread(target=closer, name="race-closer", daemon=True)
    guard.start()
    # 未修复构建上 closer 到达审计入口是确定事件（audit_entered 由 closer
    # 线程触发）；修复后 closer 被持久化锁挡住，此等待有界超时。
    closer_reached_audit = audit_entered.wait(2.0)
    audit_release.set()
    if closer_reached_audit:
        # 原始闸门仍扣住期间让 closer 的审计先行收敛（未修复构建在此
        # 写下竞争结果）；修复构建上 closer 被锁挡住，此等待有界超时。
        guard_done.wait(2.0)
    gate_release.set()
    pump.join(20)
    guard.join(20)
    assert not pump.is_alive() and not guard.is_alive() and guard_done.is_set(), (
        "concurrent finalization did not settle in bounded time"
    )
    attempts = [
        [a.status, a.usage_presence, a.usage_record_id, dict(a.usage_provided)]
        for a in run.attempts
    ]
print("RACE:" + _json.dumps({"closer_reached_audit": closer_reached_audit, "attempts": attempts}))
conn = sqlite3.connect(os.environ["DATABASE_PATH"])
rows = conn.execute(
    "SELECT call_type, model, total_tokens, normalized_total_tokens, cache_observation"
    " FROM llm_usage ORDER BY id"
).fetchall()
print("USAGE-ROWS:" + _json.dumps(rows))
'''.replace('"__GATE__"', repr(gate_target)),
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert_native_active(result)
    assert observed["count"] == 1  # 恰一次物理出站
    assert observed["peak"] == 1  # 无并发重放：守卫竞争不产生第二个物理请求
    race_line = [line for line in result.stdout.splitlines() if line.startswith("RACE:")]
    assert race_line, result.stdout[-2000:]
    race = json.loads(race_line[-1][len("RACE:"):])
    assert race["attempts"], race
    # 首写完成且 id 已赋值；并发早关的终结语义保持（truncated）；
    # 已知 payload 完整发布且不被未知行抢占。
    status, presence, record_id, usage_provided = race["attempts"][0]
    assert status == "truncated", race
    assert presence == "provided", race
    assert record_id is not None, race
    assert usage_provided.get("total_tokens") == 3, race
    usage_lines = [line for line in result.stdout.splitlines() if line.startswith("USAGE-ROWS:")]
    assert usage_lines, result.stdout[-2000:]
    usage_rows = json.loads(usage_lines[-1][len("USAGE-ROWS:"):])
    assert len(usage_rows) == 1, usage_rows  # 一次物理请求 = 一行持久化记录
    # 已知用量行而非未知行：normalized 列 3、cache_observation 非 no_usage。
    assert usage_rows[0][:3] == ["analysis", "openai/fixture", 3], usage_rows
    assert usage_rows[0][3] == 3 and usage_rows[0][4] != "no_usage", usage_rows


def test_ordinary_analyzer_natural_close_keeps_captured_raw_tail(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """旧环境变量触发原生流，尾帧用量仅持久化一次。"""
    base, observed = provider
    report_text = json.dumps(_ORDINARY_REPORT_PAYLOAD, ensure_ascii=False)
    half = len(report_text) // 2
    observed["script"] = [
        {
            "mode": "sse",
            "frames": [
                _content_frame(report_text[:half]),
                _content_frame(report_text[half:]),
                _finish_frame(),
                _usage_frame(
                    usage={"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
                ),
            ],
        }
    ]
    result = run_native(
        tmp_path,
        base,
        '''
import json as _json, os, sqlite3
from src.core.research_run import ResearchRun
from src.analyzer import GeminiAnalyzer

run = ResearchRun(60)
with run.bind():
    result = GeminiAnalyzer().analyze(
        {"code": "600002", "stock_name": "候选验收样本"},
        news_context=None,
    )
    assert result.success, result.error_message
    attempts = [
        [a.status, a.usage_presence, a.usage_record_id, dict(a.usage_provided)]
        for a in run.attempts
    ]
print("ATTEMPTS2:" + _json.dumps(attempts))
conn = sqlite3.connect(os.environ["DATABASE_PATH"])
rows = conn.execute(
    "SELECT call_type, model, total_tokens, normalized_total_tokens, cache_observation"
    " FROM llm_usage ORDER BY id"
).fetchall()
print("USAGE-ROWS:" + _json.dumps(rows))
''',
        legacy=True,
        timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1  # 恰一次物理出站（同一真实 HTTP 请求）
    attempts_line = [line for line in result.stdout.splitlines() if line.startswith("ATTEMPTS2:")]
    assert attempts_line, result.stdout[-2000:]
    attempts = json.loads(attempts_line[-1][len("ATTEMPTS2:"):])
    assert attempts, attempts
    status, presence, record_id, usage_provided = attempts[0]
    assert status == "ok", attempts  # 自然耗尽终结语义
    assert presence == "provided", attempts  # 已知 presence 保持，不被缺席覆盖
    assert record_id is not None, attempts
    assert usage_provided.get("total_tokens") == 18, attempts
    usage_lines = [line for line in result.stdout.splitlines() if line.startswith("USAGE-ROWS:")]
    assert usage_lines, result.stdout[-2000:]
    usage_rows = json.loads(usage_lines[-1][len("USAGE-ROWS:"):])
    assert len(usage_rows) == 1, usage_rows  # 一次物理请求 = 一行持久化记录
    # 已知用量行而非未知行：normalized 列 18、cache_observation 非 no_usage。
    assert usage_rows[0][:3] == ["analysis", "openai/fixture", 18], usage_rows
    assert usage_rows[0][3] == 18 and usage_rows[0][4] != "no_usage", usage_rows


@pytest.mark.parametrize("model,base", [
    ("openai/", "https://fixture.example/v1"),
    ("openai/fixture", "https://fixture.example:abc/v1"),
    ("openai/fixture", "https://fixture.example:99999/v1"),
])
def test_invalid_wire_or_port_rejected_before_dispatch(model: str, base: str) -> None:
    from src.llm.native_transport import native_draft_block_reason, resolve_native_plan

    assert native_draft_block_reason(model=model, base_url=base)
    entries = [{"model_name": "fixture", "litellm_params": {"model": model, "api_base": base}}]
    assert resolve_native_plan("fixture", entries) is None


@pytest.mark.parametrize("case", ["429", "json", "sse", "agent", "partial", "auth", "both", "market"])
def test_quota_only_backup(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], case: str
) -> None:
    base, observed = provider
    backup = tmp_path / "backup.yaml"
    backup.write_text(
        "model_list:\n  - model_name: reserve\n    litellm_params:\n"
        f"      model: openai/alternate\n      api_base: {base}/reserve\n      api_key: reserve-key\n"
    )
    quota = {"error": {"code": "insufficient_quota"}, "usage": {"total_tokens": 3}}
    first: dict[str, Any] = {"mode": "status", "code": 429}
    if case == "429":
        first["payload"] = {"error": {"message": "unsupported parameter temperature"}}
    elif case == "auth":
        first.update(code=401)
    elif case == "json":
        first.update(code=200, payload=json.dumps(quota, indent=2).encode())
    elif case in {"sse", "agent", "partial"}:
        prefix = [_metadata_frame()]
        if case == "partial":
            prefix[0]["choices"][0]["delta"]["content"] = [{"text": "started"}]
        first = {"mode": "sse", "frames": [*prefix, quota]}
    success = {"mode": "sse", "frames": [_content_frame("report" * 40), _finish_frame(), _usage_frame()]}
    if case == "market":
        first.update(code=200, payload=json.dumps(quota, indent=2).encode())
        success = {"mode": "json"}
    observed["script"] = [first, first if case == "both" else success]
    result = run_native(
        tmp_path, base,
        f'''
from src.agent.llm_adapter import LLMToolAdapter
from src.analyzer import _AllModelsFailedError
from src.llm.native_transport import NativePartialDeliveryError
run = ResearchRun(30)
case = {case!r}
with run.bind():
    if case == "agent":
        response = LLMToolAdapter().call_text([{{"role":"user", "content":"hello"}}], timeout=10)
        assert response.content == "report" * 40, response
    elif case == "market":
        assert GeminiAnalyzer().generate_text("market") == '{{"status":"ok"}}'
    else:
        try:
            text, model, usage = GeminiAnalyzer()._call_litellm("hello", {{}}, stream=True)
        except NativePartialDeliveryError:
            assert case == "partial"
        except _AllModelsFailedError:
            assert case in ("auth", "both")
        else:
            assert case not in ("partial", "auth", "both")
            assert text == "report" * 40 and model == "reserve", (text, model)
{print_attempts_expr()}''',
        extra_env={"LLM_QUOTA_FALLBACK_CONFIG": str(backup)},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    rows = attempt_rows(result)
    switched = case not in {"partial", "auth"}
    assert [r["body"]["model"] for r in observed["requests"]] == (
        ["fixture", "alternate"] if switched else ["fixture"]
    )
    assert len(rows) == observed["count"]
    assert rows[0]["status"] == ("truncated" if case == "partial" else "rejected")
    if case in {"sse", "json", "agent", "market"}:
        assert rows[0]["usage_provided"]["total_tokens"] == 3
    if switched:
        assert observed["requests"][1]["auth_values"] == ["Bearer reserve-key"]
        assert rows[1]["status"] == ("rejected" if case == "both" else "ok")


def test_quota_route_not_discoverable_by_legacy_vision_or_hotspots(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    backup = tmp_path / "backup.yaml"
    backup.write_text(
        "model_list:\n  - model_name: openai/vision\n    litellm_params:\n"
        f"      model: openai/alternate\n      api_base: {base}/reserve\n      api_key: reserve-key\n"
    )
    result = run_native(tmp_path, base, '''
from src.config import get_config, get_configured_llm_models
from src.llm.native_transport import resolve_opted_in_native_plan
from src.services.alphasift_service import _resolve_alphasift_llm_models
cfg = get_config()
assert not get_configured_llm_models(cfg.llm_model_list)
assert _resolve_alphasift_llm_models(cfg)[0] == "openai/fixture"
assert resolve_opted_in_native_plan(cfg.vision_model, cfg).deployments[0].api_base == base
''', legacy=True, extra_env={"LLM_QUOTA_FALLBACK_CONFIG": str(backup), "VISION_MODEL": "openai/vision"})
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 0


@pytest.mark.parametrize("status,padding", [(400, 0), (400, 70000), (422, 70000)])
def test_analysis_recovery_stays_on_deployment_and_learns_after_stop(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], status: int, padding: int,
) -> None:
    base, state = provider
    refuse = {"mode": "status", "code": status, "payload": {
        "pad": "x" * padding, "error": {"message": "Unsupported parameter: include_usage"},
    }}
    success = {"mode": "sse", "frames": [_content_frame("a" * 300), _finish_frame(), _usage_frame()]}
    truncated = {**success, "frames": [_content_frame("b" * 300), _finish_frame("length")]}
    busy = {"mode": "status", "code": 503, "cookie": True}
    # A is down. Only B may retry, and only a complete second stream can teach B.
    state["script"] = [busy, refuse, truncated, busy, refuse, success, busy, success]
    result = run_native(tmp_path, base, """
run = ResearchRun(45)
with run.bind():
    analyzer = GeminiAnalyzer()
    for _ in range(3):
        analyzer._call_litellm("prompt", {}, stream=True)
assert len(run.attempts) == 8 and all(a.outbound for a in run.attempts)
""", deployments=[
        {"model_name": "openai/fixture", "api_base": base + "/" + d, "api_key": "fake-" + d}
        for d in ("A", "B")
    ])
    assert result.returncode == 0, result.stderr
    requests = state["requests"]
    assert [r["path"] for r in requests] == [f"/v1/{d}/chat/completions" for d in "ABBABBAB"]
    assert [bool(r["body"].get("stream_options", {}).get("include_usage")) for r in requests] == [
        True, True, False, True, True, False, True, False,
    ]
    for req, account in zip(requests, "ABBABBAB"):
        assert req["auth_values"] == ["Bearer fake-" + account]
        assert "cookie" not in {k.lower() for k in req["headers"]}


def test_analysis_gpt_report_history_and_quota_usage(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    reserve = tmp_path / "reserve.yaml"
    reserve.write_text(json.dumps({"model_list": [{"model_name": "reserve", "litellm_params": {
        "model": "openai/gpt-6.3-astra", "api_base": base + "/reserve", "api_key": "fake-reserve",
    }}]}))
    report = json.dumps(_ORDINARY_REPORT_PAYLOAD, ensure_ascii=False)
    state["script"] = [
        {"mode": "status", "code": 429, "payload": {
            "error": {"message": "unsupported parameter temperature"}, "choices": [{"usage": {"total_tokens": 7}}],
        }},
        {"mode": "sse", "conditional_usage": True, "frames": [
            _content_frame(report), _finish_frame(), _usage_frame({"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}),
        ]},
    ] * 2
    result = run_native(tmp_path, base, """
import os, sqlite3
from src.storage import DatabaseManager
db = DatabaseManager.get_instance()
analyzer = GeminiAnalyzer()
for index in range(2):
    run = ResearchRun(60)
    with run.bind():
        report = analyzer.analyze({"code":"600002", "stock_name":"离线样本"}, news_context=None)
        assert report.success, report.error_message
    key = f"offline-{index}"
    record = db.save_analysis_history(report, key, "full", None)
    assert record and db.get_analysis_history_by_id(record).query_id == key
    assert [a.usage_provided["total_tokens"] for a in run.attempts] == [7, 5]
    with sqlite3.connect(os.environ["DATABASE_PATH"]) as conn:
        rows = conn.execute("SELECT id, total_tokens FROM llm_usage ORDER BY id").fetchall()
    assert len(rows) == (index + 1) * 2
    assert rows[-2:] == [(a.usage_record_id, a.usage_provided["total_tokens"]) for a in run.attempts]
""", extra_env={"LLM_QUOTA_FALLBACK_CONFIG": str(reserve)})
    assert result.returncode == 0, result.stderr
    assert [r["body"]["model"] for r in state["requests"]] == ["fixture", "gpt-6.3-astra"] * 2
    for req in state["requests"][1::2]:
        body = req["body"]
        assert "temperature" not in body and "max_tokens" not in body
        assert body["max_completion_tokens"] > 0 and body["stream_options"]["include_usage"]


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("content_type,case,expected", [
    ("application/json", "top", 7),
    ("application/problem+json; charset=utf-8", "choice", 7),
    ("text/html", "top", None),
    ("text/plain", "top", None),
    ("application/json", "oversized", None),
    ("application/json", "invalid", None),
])
def test_analysis_long_http_error_usage(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], stream: bool, content_type: str, case: str,
    expected: int | None,
) -> None:
    base, state = provider
    usage = {"usage": {"total_tokens": 7}}
    payload: dict[str, Any] = {
        "padding": "x" * 70000, "error": {"message": "private-detail unsupported parameter temperature"},
    }
    payload.update({"choices": [usage]} if case == "choice" else usage)
    # Valid even at the truncation boundary. An oversized JSON must be rejected, never parsed as a prefix.
    body = json.dumps(payload).encode()
    if case == "oversized":
        body = body.ljust(32 * 1024 * 1024 + 1)
    elif case == "invalid":
        body = json.dumps(usage).encode().ljust(64 * 1024) + b"invalid"
    state["script"] = [
        {"mode": "status", "code": 429, "content_type": content_type, "payload": body},
        {"mode": "sse", "frames": [_content_frame("a" * 330), _finish_frame(), _usage_frame({"total_tokens": 5})]}
        if stream else {"content": "accepted", "usage": {"total_tokens": 5}},
    ]
    result = run_native(tmp_path, base, f"""
import os, sqlite3
from src.llm.attempt import ENTRY_ANALYSIS, attempt_scope
run = ResearchRun(15)
with run.bind(), attempt_scope(ENTRY_ANALYSIS, 'protocol_replay'):
    GeminiAnalyzer()._call_litellm("hello", {{}}, stream={stream})
assert [a.status for a in run.attempts] == ["rejected", "ok"]
with sqlite3.connect(os.environ["DATABASE_PATH"]) as db:
    rows = db.execute("SELECT id, normalized_total_tokens FROM llm_usage ORDER BY id").fetchall()
assert rows == [(run.attempts[0].usage_record_id, {expected}), (run.attempts[1].usage_record_id, 5)], rows
""", deployments=[
        {"model_name": "openai/fixture", "api_base": base + path, "api_key": "test"} for path in ("/a", "/b")
    ])
    assert result.returncode == 0, result.stderr
    assert "private-detail" not in result.stdout + result.stderr
    assert [r["path"] for r in state["requests"]] == ["/v1/a/chat/completions", "/v1/b/chat/completions"]


@pytest.mark.parametrize("status,error,backup,padding", [
    (401, {"type": "rate_limit_exceeded"}, False, 0),
    (403, {"code": "insufficient_quota"}, True, 0),
    (401, {"type": "rate_limit_exceeded"}, False, 70000),
    (403, {"code": "insufficient_quota"}, True, 70000),
    (403, {"message": "insufficient_quota, too many requests"}, False, 70000),
    (200, {"message": "too many requests"}, False, 0),
    (200, {"code": "insufficient_quota"}, True, 0),
])
def test_analysis_quota_uses_wire_status_and_code(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], status: int, error: dict[str, str],
    backup: bool, padding: int,
) -> None:
    base, state = provider
    reserve = tmp_path / "reserve.yaml"
    reserve.write_text(json.dumps({"model_list": [{"model_name": "reserve", "litellm_params": {
        "model": "openai/other", "api_base": base + "/reserve", "api_key": "fake-reserve",
    }}]}))
    state["script"] = [{"mode": "status", "code": status, "payload": {"pad": "x" * padding, "error": error}},
                       {"mode": "sse", "frames": [_content_frame("a" * 300), _finish_frame(), _usage_frame()]}]
    if status == 200:
        state["script"][0] = {"mode": "sse", "frames": [{"error": error}]}
    result = run_native(tmp_path, base, f"""
from src.analyzer import _AllModelsFailedError
try:
    GeminiAnalyzer()._call_litellm("prompt", {{}}, stream=True)
except _AllModelsFailedError:
    assert not {backup}
else:
    assert {backup}
""", extra_env={"LLM_QUOTA_FALLBACK_CONFIG": str(reserve)})
    assert result.returncode == 0, result.stderr
    # A zero-delivery stream failure permits the existing same-account JSON fallback.
    expected = ["fixture", "other"] if backup else (["fixture", "fixture"] if status == 200 else ["fixture"])
    assert [r["body"]["model"] for r in state["requests"]] == expected


@pytest.mark.parametrize("minimum", [100, 250])
def test_analysis_stream_uses_configured_minimum_without_replay(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], minimum: int
) -> None:
    base, state = provider
    state["script"] = [
        {"mode": "sse", "frames": [_content_frame("x" * size), _finish_frame()]}
        for size in (minimum, minimum - 1)
    ]
    result = run_native(tmp_path, base, """
from src.llm.native_transport import NativePartialDeliveryError
import os
minimum = int(os.environ["LLM_STREAM_MIN_RESPONSE_CHARS"])
analyzer = GeminiAnalyzer()
text, _, _ = analyzer._call_litellm("hello", {}, stream=True)
assert text == "x" * minimum
try:
    analyzer._call_litellm("hello", {}, stream=True)
except NativePartialDeliveryError:
    pass
else:
    raise AssertionError("short response accepted")
""", extra_env={"LLM_STREAM_MIN_RESPONSE_CHARS": str(minimum)})
    assert result.returncode == 0, result.stderr
    assert state["count"] == 2


def test_analysis_never_replays_delivered_short_text_or_tools(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    state["script"] = [
        {"mode": "sse", "frames": [_content_frame("short"), _finish_frame()]},
        {"mode": "sse", "frames": [_tool_call_frame(), _finish_frame("tool_calls")]},
    ]
    result = run_native(tmp_path, base, """
from src.llm.native_transport import NativePartialDeliveryError
for _ in range(2):
    try:
        GeminiAnalyzer()._call_litellm("hello", {}, stream=True)
    except NativePartialDeliveryError:
        continue
    raise AssertionError("partial response accepted")
""")
    assert result.returncode == 0, result.stderr
    assert state["count"] == 2


def test_analysis_recovery_early_close_and_invalid_report_do_not_teach(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    reject = {"mode": "status", "code": 400, "payload": {"error": {"message": "unsupported parameter stream_options"}}}
    reply = _content_frame("a" * 300)
    reply["choices"][0]["finish_reason"] = "stop"
    ok = {"mode": "sse", "frames": [reply, _usage_frame()]}
    state["script"] = [reject, ok, reject, ok, ok]
    result = run_native(tmp_path, base, """
from src.analyzer import _AllModelsFailedError
analyzer = GeminiAnalyzer()
analyzer._dispatch_litellm_completion("openai/fixture", {"model": "openai/fixture", "messages": [],
    "stream": True, "timeout": 4}, config=analyzer._get_runtime_config(), stream_consumer=next)
try:
    analyzer._call_litellm("hello", {}, stream=True, response_validator=analyzer._validate_json_response)
except _AllModelsFailedError:
    pass
else:
    raise AssertionError("invalid report accepted")
analyzer._call_litellm("hello", {}, stream=True)
""")
    assert result.returncode == 0, result.stderr
    assert ["stream_options" in r["body"] for r in state["requests"]] == [True, False, True, False, True]


def test_analysis_prechecks_every_deployment_before_dispatch(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    result = run_native(tmp_path, base, """
from src.llm.native_transport import resolve_native_plan, NativeProviderError
from src.llm.analysis_transport import dispatch_analysis
p = {"model":"openai/fixture","api_key":"fixture","api_base":base}
for key, override in [("default_headers", {"Authorization":"unexpected"}), ("headers", {"X-Key":"bad"}),
                      ("extra_body", {"model":"other"}), ("extra_body", {"stream": False})]:
    entries = [{"model_name":"demo","litellm_params":item} for item in (p, {**p, key:override})]
    try:
        dispatch_analysis(resolve_native_plan("demo",entries), {"messages":[],"timeout":3})
    except NativeProviderError:
        continue
    raise AssertionError(key)
""")
    assert result.returncode == 0, result.stderr
    assert state["count"] == 0


@pytest.mark.parametrize("different_host", [False, True])
def test_analysis_authorized_order_and_headers(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], different_host: bool
) -> None:
    base, state = provider
    other = base.replace("127.0.0.1", "localhost") if different_host else base
    state["script"] = [
        {"mode": "status", "code": code, "cookie": True} for code in (503, 429, 503)
    ] + [{"mode": "sse", "frames": [_content_frame("a" * 300), _finish_frame()]}]
    result = run_native(tmp_path, base, """
analyzer = GeminiAnalyzer()
cfg = analyzer._get_runtime_config()
def entry(label, alias, url):
    return {"model_name": alias, "litellm_params": {"model": "openai/fixture", "api_base": url + "/" + label,
        "api_key": "fake-" + label, "extra_headers": {"X-Fixture-Account": label}}}
cfg.llm_model_list = [entry("A","openai/fixture",base), entry("C","openai/fixture",sys.argv[1].replace(
    "127.0.0.1", "localhost") if __DIFFERENT__ else base), entry("B","backup",base), entry("X","forbidden",base)]
cfg.litellm_fallback_models = ["backup"]
cfg.quota_fallback_deployment = entry("R","reserve",base)
run = ResearchRun(30)
with run.bind():
    analyzer._call_litellm("prompt", {}, stream=True)
assert len(run.attempts) == 4
""".replace("__DIFFERENT__", str(different_host)))
    assert result.returncode == 0, result.stderr
    assert [req["path"] for req in state["requests"]] == [f"/v1/{x}/chat/completions" for x in "ACRB"]
    for req, label in zip(state["requests"], "ACRB"):
        headers = {key.lower(): value for key, value in req["headers"].items()}
        assert headers["host"] == (other if label == "C" else base).split("/")[2]
        assert req["auth_values"] == ["Bearer fake-" + label]
        assert headers["x-fixture-account"] == label and "cookie" not in headers


def test_analysis_redirect_no_replay(tmp_path: Path, provider: tuple[str, dict[str, Any]]) -> None:
    base, state = provider
    state["script"] = [{"mode": "status", "code": 307, "location": base + "/forbidden"}]
    result = run_native(tmp_path, base, """
from src.analyzer import _AllModelsFailedError
try:
    GeminiAnalyzer()._call_litellm("hello", {}, stream=True)
except _AllModelsFailedError:
    pass
else:
    raise AssertionError("redirect accepted")
""")
    assert result.returncode == 0, result.stderr
    assert state["count"] == 1


def test_analysis_does_not_retry_an_already_omitted_parameter(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    state["script"] = [{"mode": "status", "code": 400, "payload": {
        "error": {"message": "unsupported parameter: temperature"},
    }}]
    result = run_native(tmp_path, base, """
from src.analyzer import _AllModelsFailedError
try:
    GeminiAnalyzer()._call_litellm("hello", {}, stream=True)
except _AllModelsFailedError:
    pass
else:
    raise AssertionError("400 accepted")
""", deployments=[{"model_name": "openai/gpt-6.3-astra", "api_base": base, "api_key": "fake"}],
        extra_env={"LITELLM_MODEL": "openai/gpt-6.3-astra"})
    assert result.returncode == 0, result.stderr
    assert state["count"] == 1
    assert "temperature" not in state["requests"][0]["body"]


def test_analysis_raw_usage_stream_and_json(tmp_path: Path, provider: tuple[str, dict[str, Any]]) -> None:
    base, state = provider
    samples = [None, {}, {"total_tokens": 0}, {"prompt_tokens": 3}, {"prompt_tokens": 3, "completion_tokens": 2},
               {"total_tokens": True}, {"total_tokens": 1.5}, {"total_tokens": 2**80}]
    for usage in samples:
        frames = [_content_frame("a" * 300), _finish_frame()]
        if usage is not None:
            frames += [_usage_frame(), {"choices": [{"index": 0, "delta": {}, "usage": usage}]}]
        state["script"].extend([{"mode": "sse", "frames": frames}, {"usage": usage}])
    result = run_native(tmp_path, base, """
from src.llm.usage import normalize_litellm_usage
analyzer = GeminiAnalyzer()
run = ResearchRun(60)
with run.bind():
    for expected in SAMPLES:
        for stream in (True, False):
            analyzer._call_litellm("hello", {}, stream=stream)
            a = run.attempts[-1]
            if expected is None:
                assert not a.usage_provided
                continue
            assert a.usage_presence == "provided", a.usage_presence
            total = expected.get("total_tokens", 0)
            assert a.usage_provided == (expected if type(total) is int else {}), a.usage_provided
            if type(total) is not int or total > 2**63:
                assert normalize_litellm_usage(a.usage_provided, model="fixture")["normalized_total_tokens"] is None
""".replace("SAMPLES", repr(samples)))
    assert result.returncode == 0, result.stderr
    assert state["count"] == 2 * len(samples)


@pytest.mark.parametrize("stage", ["blocked", "run", "probe", "headers"])
def test_analysis_cancel_during_connection_or_headers(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], stage: str
) -> None:
    base, state = provider
    state["script"] = [] if stage != "headers" else [{"mode": "drip_headers", "for_seconds": 5}]
    result = run_native(tmp_path, base, """
import socket, threading
from src.llm.native_transport import stream_stop_probe_scope
stage = STAGE
before_send = stage != "headers"
disconnected = threading.Event()
entered, release = threading.Event(), threading.Event()
real = socket.getaddrinfo
def delayed(host, port, *args, **kwargs):
    if host == "127.0.0.1":
        entered.set()
        if stage == "blocked":
            assert release.wait(6)
        else:
            # Connect within the same consumer poll that saw a live request.
            time.sleep(0.07)
            if stage == "probe":
                disconnected.set()
            else:
                run.stop("cancelled")
            time.sleep(0.05)
    return real(host, port, *args, **kwargs)
run = ResearchRun(15)
analyzer = GeminiAnalyzer()
if before_send:
    socket.getaddrinfo = delayed
def cancel():
    if stage in ("run", "probe"):
        return
    if before_send:
        assert entered.wait(4)
    else:
        deadline = time.monotonic() + 4
        while not json.load(urllib.request.urlopen(base + "/state"))["count"]:
            assert time.monotonic() < deadline
            time.sleep(0.01)
    run.stop("cancelled")
worker = threading.Thread(target=cancel)
worker.start()
try:
    with run.bind(), stream_stop_probe_scope(disconnected.is_set):
        analyzer._call_litellm("hello", {"timeout_seconds": 5}, stream=True)
except Exception:
    assert len(run.attempts) == 1
    a = run.attempts[0]
    assert a.outbound == (not before_send), a.status
    assert a.usage_record_id is None
    assert a.status == ("stopped_pre_outbound" if before_send else "cancelled_in_flight"), a.status
else:
    raise AssertionError("cancel ignored")
finally:
    release.set()
    worker.join()
    socket.getaddrinfo = real
for t in threading.enumerate():
    if t.name == "native-transport-pump":
        t.join(3)
        assert not t.is_alive()
with ResearchRun(10).bind():
    assert analyzer.generate_text("permit") == '{"status":"ok"}'
""".replace("STAGE", repr(stage)))
    assert result.returncode == 0, result.stderr
    assert state["count"] == (2 if stage == "headers" else 1)
    assert state["requests"][-1]["body"]["messages"][-1]["content"] == "permit"


def test_close_interrupts_waiting_consumer_without_deadline_or_replay(
    tmp_path: Path, provider: tuple[str, dict[str, Any]],
) -> None:
    base, state = provider
    state["script"] = [
        {"mode": "status", "code": 400, "payload": {"error": {"message": "Unsupported parameter: include_usage"}}},
        {"mode": "drip_raw"},
        {"mode": "sse", "frames": [_content_frame("ok"), _finish_frame()]},
    ]
    result = run_native(tmp_path, base, """
import threading
from src.config import get_config
from src.llm import concurrency
from src.llm.analysis_transport import dispatch_analysis
from src.llm.native_transport import NativeStreamStopRequested, resolve_native_plan, stream_stop_probe_scope

plan = resolve_native_plan("openai/fixture", get_config().llm_model_list)
kwargs = {"stream": True, "messages": [{"role": "user", "content": "close"}]}
waiting = threading.Event()
streams = []
errors = []

def consume(stream):
    streams.append(stream)
    # Observe the first poll inside next() without requesting cancellation.
    with stream_stop_probe_scope(lambda: waiting.set() or False):
        return next(stream)

def request():
    try:
        dispatch_analysis(plan, kwargs, stream_consumer=consume)
    except Exception as exc:
        errors.append(exc)

worker = threading.Thread(target=request, daemon=True)
worker.start()
assert waiting.wait(3), errors
assert streams[0].remaining_timeout is None
streams[0].close()
worker.join(1)
assert not worker.is_alive(), "close left the consumer waiting"
assert len(errors) == 1 and isinstance(errors[0], NativeStreamStopRequested), errors
assert not streams[0].consumed and concurrency._in_flight == 0
assert dispatch_analysis(plan, kwargs, stream_consumer=list)
""", deployments=[
        {"model_name": "openai/fixture", "api_base": base + "/" + name, "api_key": "fixture"}
        for name in ("A", "B")
    ])
    assert result.returncode == 0, result.stderr
    assert [r["path"] for r in state["requests"]] == ["/v1/A/chat/completions"] * 3
    assert [r["body"].get("stream_options") for r in state["requests"]] == [
        {"include_usage": True}, None, {"include_usage": True},
    ]


def test_channel_probe_corrects_stream_once_without_learning_from_early_close(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    rejection = {"mode": "status", "code": 400, "payload": {
        "error": {"message": "Unsupported parameter: include_usage is not supported"}
    }}
    state["script"] = [{}, rejection, {
        "mode": "sse_then_drip", "frames": [_content_frame("OK")],
    }, {}, rejection, rejection]
    result = run_native(tmp_path, base, '''
from src.services.system_config_service import SystemConfigService
for expected in ("passed", "failed"):
    start = time.monotonic()
    result = SystemConfigService().test_llm_channel(
        name="fixture", protocol="openai", base_url=base, api_key="k-native",
        models=["fixture"], capability_checks=["stream"], timeout_seconds=10,
    )
    assert result["success"] and result["capability_results"]["stream"]["status"] == expected, result
    assert time.monotonic() - start < 5
import os, sqlite3
with sqlite3.connect(os.environ["DATABASE_PATH"]) as db:
    rows = db.execute("SELECT normalized_total_tokens FROM llm_usage WHERE call_type='channel_test' ORDER BY id").fetchall()
assert rows == [(18,), (None,), (None,), (18,), (None,), (None,)], rows
''')
    assert result.returncode == 0, result.stdout + result.stderr
    assert [r["body"].get("stream_options") for r in state["requests"]] == [
        None, {"include_usage": True}, None,
    ] * 2


@pytest.mark.parametrize(("mode", "save"), [("schedule", True), ("schedule", False), ("api", True), ("api", False), ("cli", True)])
def test_scheduled_market_review_requires_readable_history(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], mode: str, save: bool,
) -> None:
    base, state = provider
    state["script"] = [{"content": '{"selected":[2]}'}]
    from tests.test_scheduler_llm_routing import write_kimi_profile

    scheduled = mode == "schedule"
    profile = tmp_path / "scheduler.yaml"
    write_kimi_profile(profile, base, "daily")
    result = run_native(tmp_path, base, f'''
from unittest.mock import patch
import main, os, sqlite3
from src.market_analyzer import MarketAnalyzer, MarketOverview
from src.storage import DatabaseManager
MarketAnalyzer.get_market_overview = lambda self: MarketOverview(date="2026-01-05")
MarketAnalyzer.search_market_news = lambda self: [{{"title":"first news"}}, {{"title":"selected news"}}]
if not {save}:
    DatabaseManager.save_analysis_history = lambda *args, **kwargs: 0
if {mode == "api"}:
    from api.v1.endpoints.schedule import trigger_task
    from src.config import get_config
    from src.services.task_queue import get_task_queue
    queue = get_task_queue()
    task_id = trigger_task(None, "market_review", get_config()).task_id
    for _ in range(300):
        task = queue.get_task(task_id)
        if task.status.value in ("completed", "failed"):
            break
        time.sleep(0.05)
    assert task.status.value == ({"'completed'" if save else "'failed'"}), task
else:
    mode = ["--schedule", "--no-run-immediately"] if {scheduled} else ["--market-review"]
    sys.argv = ["main.py", *mode, "--force-run", "--no-notify"]
    with patch("main._setup_bootstrap_logging"), patch("main._setup_runtime_logging"), patch("src.scheduler.run_with_schedule") as run:
        assert main.main() == 0
    if {scheduled}:
        tasks = run.call_args.kwargs["daily_tasks"]
        next(t["task"] for t in tasks if t["name"] == "market_review")()
db = sqlite3.connect(os.environ["DATABASE_PATH"])
assert db.execute("SELECT total_tokens FROM llm_usage WHERE call_type='market_review'").fetchall() == [(18,)]
if {mode != "cli"}:
    status = db.execute("SELECT status FROM scheduled_task_log WHERE task_name='market_review' ORDER BY id DESC").fetchone()
    assert status == ({"'success'" if save else "'failed'"},), status
reports = db.execute("SELECT raw_result FROM analysis_history").fetchall()
if {save}:
    assert len(reports) == 1 and 'selected news' in reports[0][0], reports
else:
    assert not reports
''', extra_env={
        "SCHEDULER_LITELLM_CONFIG": str(profile), "FIXTURE_KEY": "daily-fixture",
        "MARKET_REVIEW_TIME": "18:30", "MARKET_REVIEW_REGION": "cn",
        "REPORT_DIR": str(tmp_path), "SEARXNG_PUBLIC_INSTANCES_ENABLED": "false",
    })
    assert result.returncode == 0, result.stdout + result.stderr
    expected = "/v1/daily/v1/chat/completions" if scheduled else "/v1/chat/completions"
    assert [req["path"] for req in state["requests"]] == [expected]
    body = state["requests"][0]["body"]
    assert not body.get("stream")
    assert body["model"] == ("k3.1-pro" if scheduled else "fixture")
    assert body.get("reasoning_effort") == ("low" if scheduled else None)


@pytest.mark.parametrize("primary", ["kimi-k3.1-pro", "MiniMax-M4", "gpt-6.3-astra", "MiniMax-M3.1-Flash", "kimi-k2.6"])
def test_analysis_mixed_alias_uses_actual_target_parameters(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], primary: str,
) -> None:
    base, state = provider
    state["script"] = [{"mode": "status", "code": 503}, {"content": "backup"}]
    result = run_native(tmp_path, base, '''
assert GeminiAnalyzer().generate_text("fixture", max_tokens=512, temperature=0.23) == "backup"
''', deployments=[
        {"model_name": "openai/fixture", "model": "openai/" + model,
         "api_base": base + "/" + path, "api_key": "fixture-key", "temperature": 0.41}
        for path, model in (("first", primary), ("second", "other"))
    ])
    assert result.returncode == 0, result.stderr
    first, second = [r["body"] for r in state["requests"]]
    assert first["model"] == primary and second["model"] == "other"
    if primary == "gpt-6.3-astra":
        assert first["max_completion_tokens"] == 512 and "max_tokens" not in first
    if primary == "MiniMax-M3.1-Flash":
        assert "thinking" not in first and "reasoning_effort" not in first
    elif primary == "kimi-k2.6":
        assert first["temperature"] == 1
    else:
        assert "temperature" not in first
    assert second["temperature"] == 0.23 and second["max_tokens"] == 512
    assert "thinking" not in second and "reasoning_effort" not in second


def test_channel_save_reload_and_capabilities_share_the_same_account(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    state["script"] = [
        {"sleep": 1.5, "content": "previous"}, {}, {},
        {"mode": "status", "code": 200, "payload": {"choices": [{
            "index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "tool_calls": [{
                "type": "function", "id": "probe",
                "function": {"name": "dsa_probe_echo", "arguments": '{"text":"ok"}'},
            }]},
        }]}},
        {"mode": "sse", "frames": [_content_frame("OK")]}, {}, {"content": "current"},
    ]
    result = run_native(tmp_path, base, '''
from concurrent.futures import ThreadPoolExecutor
from src.services.system_config_service import SystemConfigService
service = SystemConfigService()
def save(label):
    values = dict(LLM_CHANNELS="demo", LLM_DEMO_PROTOCOL="openai", LLM_DEMO_MODELS="MiniMax-M3.1-Flash",
                  LLM_DEMO_BASE_URL=base+"/"+label, LLM_DEMO_API_KEY="key-"+label,
                  LITELLM_MODEL="openai/MiniMax-M3.1-Flash", LLM_DEMO_EXTRA_HEADERS=json.dumps({"X-Fixture-Account":label}))
    items = [{"key":k,"value":v} for k,v in values.items()]
    check = service.validate(items)
    assert check["valid"], check
    result = service.update(service.get_config(False)["config_version"], items)
    assert result["success"] and result["reload_triggered"], result
save("previous")
with ThreadPoolExecutor(1) as executor:
    previous = executor.submit(GeminiAnalyzer().generate_text, "old")
    for _ in range(100):
        if json.load(urllib.request.urlopen(base, timeout=1))["active"]:
            break
        time.sleep(0.02)
    assert not previous.done()
    save("current")
    assert previous.result() == "previous"
result = service.test_llm_channel(name="demo", protocol="openai", base_url=base+"/current",
    api_key="key-current", models=["MiniMax-M3.1-Flash"], capability_checks=["json","tools","stream","vision"])
assert result["success"] and all(item["status"] == "passed" for item in result["capability_results"].values()), result
assert GeminiAnalyzer().generate_text("new") == "current"
''', extra_env={"LITELLM_CONFIG": "", "LITELLM_MODEL": "", "MINIMAX_REASONING_EFFORT": "high"})
    assert result.returncode == 0, result.stdout + result.stderr
    requests = state["requests"]
    assert len(requests) == 7
    for index, req in enumerate(requests):
        account = "previous" if not index else "current"
        assert req["path"] == f"/v1/{account}/chat/completions"
        assert req["auth_values"] == ["Bearer key-" + account]
        assert {k.lower(): v for k, v in req["headers"].items()}["x-fixture-account"] == account
        body = req["body"]
        assert body["model"] == "MiniMax-M3.1-Flash" and body["reasoning_effort"] == "high"
        assert body["thinking"] == {"type": "adaptive"}
        assert bool(body.get("stream")) == (index == 4)
    assert requests[2]["body"]["response_format"]["type"] == "json_object"
    assert requests[3]["body"]["tool_choice"]["function"]["name"] == "dsa_probe_echo"
    assert requests[5]["body"]["messages"][0]["content"][1]["type"] == "image_url"


@pytest.mark.parametrize("invalid", [{"unexpected_parameter": "true"}, {"api_key": "os.environ/ABSENT_FIXTURE_KEY"}])
def test_settings_preflight_blocks_invalid_selected_yaml_group(
    invalid: dict[str, str], tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    result = run_native(tmp_path, base, '''
import os
from src.services.system_config_service import SystemConfigService, ConfigValidationError
service = SystemConfigService()
items = [{"key":"LITELLM_CONFIG","value":os.environ["LITELLM_CONFIG"]},
         {"key":"LITELLM_MODEL","value":"openai/fixture"}]
assert service.get_setup_status()["checks"][0]["status"] == "needs_action"
probe = service.test_llm_channel(name="fixture", protocol="openai", base_url=base, api_key="fixture-key",
                                 models=["fixture"])
assert not probe["success"] and probe["error_code"] == "unsupported_transport", probe
check = service.validate(items)
assert not check["valid"] and any(i["code"]=="unsupported_transport" for i in check["issues"]), check
try:
    service.update(service.get_config(False)["config_version"], items)
except ConfigValidationError:
    pass
else:
    raise AssertionError("invalid group accepted")
''', deployments=[
        {"model_name": "openai/fixture", "api_base": base, "api_key": "fixture-key"},
        {"model_name": "openai/fixture", "api_base": base, "api_key": "fixture-key", **invalid},
    ])
    assert result.returncode == 0, result.stderr
    assert not state["requests"]


def test_channel_probe_matches_yaml_only_for_exact_target_and_never_uses_reserve(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    reserve = tmp_path / "reserve.yaml"
    reserve.write_text(
        "model_list:\n  - model_name: reserve\n    litellm_params:\n"
        f"      model: openai/alternate\n      api_base: {base}/reserve\n      api_key: reserve-key\n"
    )
    state["script"] = [{}, {}, {}, {"mode": "status", "code": 429}]
    result = run_native(tmp_path, base, '''
from src.services.system_config_service import SystemConfigService
service = SystemConfigService()
for url, key in [(base,"fixture-key"), (base+"/other","fixture-key"), (base,"new-key")]:
    result = service.test_llm_channel(name="fixture", protocol="openai", base_url=url, api_key=key, models=["k3.1-pro"])
    assert result["success"], result
result = service.test_llm_channel(name="fixture", protocol="openai", base_url=base, api_key="fixture-key",
                                  models=["k3.1-pro"], capability_checks=["json"])
assert not result["success"] and result["details"]["reason"] == "rate_limit", result
assert result["capability_results"]["json"]["status"] == "skipped"
''', deployments=[{
        "model_name": "openai/k3.1-pro", "api_base": base, "api_key": "fixture-key",
        "allowed_openai_params": "[reasoning_effort]", "reasoning_effort": "low",
        "extra_headers": "{X-Fixture-Account: original}",
    }], extra_env={"LITELLM_MODEL": "openai/k3.1-pro", "LLM_QUOTA_FALLBACK_CONFIG": str(reserve)})
    assert result.returncode == 0, result.stderr
    requests = state["requests"]
    assert [r["body"].get("reasoning_effort") for r in requests] == ["low", None, None, "low"]
    assert [any(k.lower() == "x-fixture-account" for k in r["headers"]) for r in requests] == [True, False, False, True]


def test_saved_probe_preserves_mixed_group_policy_and_requires_visible_stream_content(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    state["script"] = [{}, {"mode": "sse", "frames": [_content_frame("   "), _finish_frame()]}]
    result = run_native(tmp_path, base, '''
from src.services.system_config_service import SystemConfigService
result = SystemConfigService().test_llm_channel(
    name="fixture", protocol="openai", base_url=base, api_key="fixture-key",
    models=["MiniMax-M3.1-Flash"], capability_checks=["stream"],
)
assert result["success"] and result["capability_results"]["stream"]["status"] == "failed", result
''', deployments=[
        {"model_name": "openai/MiniMax-M3.1-Flash", "api_base": base, "api_key": "fixture-key"},
        {"model_name": "openai/MiniMax-M3.1-Flash", "model": "openai/other",
         "api_base": base + "/other", "api_key": "other-key"},
    ])
    assert result.returncode == 0, result.stderr
    assert [r["path"] for r in state["requests"]] == ["/v1/chat/completions"] * 2
    assert all("thinking" not in r["body"] for r in state["requests"])


@pytest.mark.parametrize("fallback", [None, ""])
def test_yaml_role_quota_isolation_and_no_implicit_fallback(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], fallback: str | None,
) -> None:
    base, state = provider
    env = {}
    for setting, role in (("LLM_QUOTA_FALLBACK_CONFIG", "api-reserve"),
                          ("SCHEDULER_LLM_QUOTA_FALLBACK_CONFIG", "daily-reserve")):
        path = tmp_path / (role + ".yaml")
        path.write_text(
            f"model_list:\n  - model_name: {role}\n    litellm_params:\n"
            f"      model: openai/{role}\n      api_base: {base}/{role}\n      api_key: {role}-key\n"
        )
        env[setting] = str(path)
    if fallback is not None:
        env["LITELLM_FALLBACK_MODELS"] = fallback
    state["script"] = [{"mode": "status", "code": 429}, {"mode": "status", "code": 429}] * 2
    result = run_native(tmp_path, base, '''
from src.config import Config
assert GeminiAnalyzer().generate_text("manual") is None
Config.reload_for_scheduler()
assert GeminiAnalyzer().generate_text("scheduled") is None
''', deployments=[
        {"model_name": "openai/fixture", "api_base": base, "api_key": "fixture-key"},
        {"model_name": "openai/unapproved", "api_base": base + "/other", "api_key": "other-key"},
    ], extra_env=env)
    assert result.returncode == 0, result.stderr
    assert [r["body"]["model"] for r in state["requests"]] == ["fixture", "api-reserve", "fixture", "daily-reserve"]


def test_no_standalone_model_sender_or_request_builder() -> None:
    """Callers must use the authorized deployment path for both JSON and SSE."""
    from src.llm import native_transport

    assert not hasattr(native_transport, "native_completion")
    assert not hasattr(native_transport, "build_chat_completions_request")


def test_analysis_recovery_stays_with_legacy_account(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [
        {"mode": "status", "code": 400, "payload": {"error": {"message": "Unsupported parameter: temperature"}}},
        {}, {}, {"mode": "status", "code": 503}, {},
    ]
    result = run_native(tmp_path, base, """
from src.config import get_config
config = get_config()
config.llm_model_list = [
    {"model_name": "__legacy_openai__", "litellm_params": {
        "model": "__legacy_openai__", "api_key": label, "api_base": base + "/" + label,
        "extra_headers": {"X-Fixture-Account": label},
    }} for label in ("strict", "flex")
]
analyzer = GeminiAnalyzer(config=config)
for _ in range(3):
    assert analyzer.generate_text("fixture", temperature=0.2)
""", legacy=True)
    assert result.returncode == 0, result.stdout + result.stderr
    requests = observed["requests"]
    assert [r["body"].get("temperature") for r in requests] == [0.2, None, None, None, 0.2]
    for request, label in zip(requests, ["strict"] * 4 + ["flex"], strict=True):
        assert request["path"] == f"/v1/{label}/chat/completions"
        assert request["body"]["model"] == "fixture"
        assert request["headers"]["X-Fixture-Account"] == label
        assert request["auth_values"] == ["Bearer " + label]


def test_recovery_spends_only_remaining_budget(provider: tuple[str, dict[str, Any]]) -> None:
    from src.llm.analysis_transport import dispatch_analysis
    from src.llm.native_transport import NativeDeployment, NativePlan, NativeTimeoutError

    base, state = provider
    state["script"] = [
        {"mode": "status", "sleep": 0.5, "code": 400,
         "payload": {"error": {"message": "Unsupported parameter: temperature"}}},
        {"sleep": 0.7},
    ]
    deployment = NativeDeployment(alias="fixture", wire_model="fixture", api_base=base, api_key="fixture")
    with pytest.raises(NativeTimeoutError):
        dispatch_analysis(
            NativePlan(deployment.alias, (deployment,)),
            {"messages": [{"role": "user", "content": "test"}], "temperature": 0.5, "timeout": 1.0},
        )
    assert [r["body"].get("temperature") for r in state["requests"]] == [0.5, None]


def test_saved_channel_checks_siblings_but_only_sends_its_own_headers(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    result = run_native(tmp_path, base, '''
from src.config import Config
from src.services.system_config_service import SystemConfigService
config = Config.get_instance()
service = SystemConfigService()
def check(name):
    return service.test_llm_channel(name=name, protocol="openai", base_url=base,
                                    api_key="fixture-key", models=["fixture"])
env = dict(LLM_A_PROTOCOL="openai", LLM_B_PROTOCOL="openai", LLM_A_MODELS="fixture", LLM_B_MODELS="fixture",
           LLM_A_BASE_URL=base, LLM_B_BASE_URL="", LLM_A_API_KEY="fixture-key", LLM_B_API_KEY="fixture-key",
           LLM_A_EXTRA_HEADERS='{"X-Fixture-Account":"a"}', LLM_B_EXTRA_HEADERS='{"X-Fixture-Account":"b"}')
for url in ("", base):
    env["LLM_B_BASE_URL"] = url
    config.llm_channels = Config._parse_llm_channels("a,b", env=env)
    config.llm_model_list = Config._channels_to_model_list(config.llm_channels)
    assert len(config.llm_model_list) == 2
    if not url:
        assert check("a")["error_code"] == "unsupported_transport"
    else:
        assert check("b")["success"]
        assert check("draft")["success"]
''')
    assert result.returncode == 0, result.stderr
    assert [{k.lower(): v for k, v in r["headers"].items()}.get("x-fixture-account") for r in state["requests"]] == ["b", None]


@pytest.mark.parametrize(("location", "content_type", "reported", "expected"), [
    ("top", "application/json", 7, 7),
    ("choice", "text/plain", 7, 7),
    ("choice", None, 7, 7),
    ("top", "application/json", 0, 0),
    ("choice", "application/json", True, None),
    ("missing", "application/json", None, None),
])
def test_analysis_json_instead_of_stream_falls_back_once_without_delivery(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], location: str,
    content_type: str | None, reported: int | None, expected: int | None,
) -> None:
    base, state = provider
    choice: dict[str, Any] = {"message": {"role": "assistant", "content": "private-response" + "x" * 70000}}
    payload: dict[str, Any] = {"choices": [choice]}
    if location != "missing":
        if location == "top":
            choice["usage"] = {"total_tokens": 99}
        (payload if location == "top" else choice)["usage"] = {
            "total_tokens": reported,
            "extra": "private-usage",
            "prompt_tokens_details": {"cached_tokens": "²" if location == "top" else "5" * 5000},
        }
    state["script"] = [
        {"mode": "status", "code": 200, "payload": payload, "content_type": content_type},
        {"content": "accepted", "usage": {"total_tokens": 5}},
    ]
    result = run_native(tmp_path, base, """
import os, sqlite3
from src.llm.attempt import ENTRY_ANALYSIS, attempt_scope
run = ResearchRun(15)
with run.bind(), attempt_scope(ENTRY_ANALYSIS, "protocol_replay"):
    text, _, _ = GeminiAnalyzer()._call_litellm("hello", {"timeout_seconds": 5}, stream=True)
assert text == "accepted", text
first, second = run.attempts
assert first.outbound and second.outbound and first.attempt_id != second.attempt_id
assert (first.status, second.status) == ("provider_error", "ok")
expected = EXPECTED
assert first.usage_provided == ({} if expected is None else {"total_tokens": expected}), first
assert second.usage_provided == {"total_tokens": 5}
with sqlite3.connect(os.environ["DATABASE_PATH"]) as db:
    rows = db.execute("SELECT id, total_tokens, normalized_total_tokens, provider_usage_json FROM llm_usage ORDER BY id").fetchall()
assert [r[:3] for r in rows] == [(first.usage_record_id, expected or 0, expected), (second.usage_record_id, 5, 5)], rows
assert "private-" not in repr(rows)
""".replace("EXPECTED", repr(expected)))
    assert result.returncode == 0, result.stderr
    assert "private-" not in result.stdout + result.stderr
    assert "int()" not in result.stderr
    assert [r["body"].get("stream") for r in state["requests"]] == [True, None]
