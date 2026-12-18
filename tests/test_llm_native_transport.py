# -*- coding: utf-8 -*-
"""issue #183 原生 HTTPX/SSE 传输边界。

全部用例走回环 HTTP/SSE 供应商（ThreadingHTTPServer），不 mock 传输/账本/名额层，
不产生真实供应商计费调用。断言应用级回执：逐物理请求的审计行、显式零用量与
缺报区分、排队取消零出站、共享单调预算、早关流后名额归还、部分结果语义。
"""

import json
import os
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
                if key.lower() in {"authorization", "x-api-key", "content-type", "accept"}
                or key.lower().startswith("x-fixture")
            }
            with lock:
                state["count"] += 1
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
                state["requests"].append(
                    {"path": self.path, "headers": headers, "body": body}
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
                    if isinstance(payload, dict):
                        payload = json.dumps(payload).encode()
                    self.send_response(int(behavior.get("code", 500)))
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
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
                    payload = sse_bytes(behavior["frames"], done=behavior.get("done", True))
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if mode == "sse_then_drop":
                    # 发出给定帧后直接断开连接（无终结帧）。
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    payload = sse_bytes(behavior["frames"], done=False)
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
    环境模式（无 LITELLM_CONFIG），用于验证原生拒绝接管的渠道保持 LiteLLM。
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
    """原生用例守卫：原生解析失败会打保持 LiteLLM 的明确标签。"""
    assert "keeps the LiteLLM path" not in (result.stdout + result.stderr), (
        result.stdout + result.stderr
    )


def attempt_rows(result: subprocess.CompletedProcess[str]) -> list[dict[str, Any]]:
    """子进程打印的 JSON 行：run.attempts 的关键字段。

    同时守卫原生激活：原生解析失败会打保持 LiteLLM 的明确标签，用例必须
    在该标签缺席时才允许读取账本断言。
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


def _usage_frame() -> dict[str, Any]:
    return {
        "id": "fixture",
        "object": "chat.completion.chunk",
        "model": "fixture",
        "choices": [],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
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
        use_channel_router=False,
        router_model_names=set(),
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


def test_buffered_stream_drop_retries_fresh_full_text_within_budget(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """分析器私有缓冲的流中断（部分文本从未到达调用方）→ 按剩余预算重试。

    断言缓冲边界：progress 回调只收到字符计数值，"PARTIAL-" 文本从未作为
    文本暴露给调用方；最终文本是全新完整响应，无部分拼接。
    """
    base, observed = provider
    observed["script"] = [
        {"mode": "sse_then_drop", "frames": [_content_frame("PARTIAL-")]},
        {"content": "FRESH-FULL-TEXT"},
    ]
    result = run_native(
        tmp_path,
        base,
        f'''
run = ResearchRun(60)
with run.bind():
    progress: list[int] = []
    text = GeminiAnalyzer()._call_litellm(
        "hello",
        {{"max_tokens": 64, "temperature": 0.7}},
        stream=True,
        stream_progress_callback=progress.append,
    )
    assert text[0] == "FRESH-FULL-TEXT", text  # 全新完整文本，无 PARTIAL 拼接
    assert all(isinstance(v, int) for v in progress), progress  # 只交付计数，不交付文本
    assert "PARTIAL" not in json.dumps(text), text
{print_attempts_expr()}''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 2
    rows = attempt_rows(result)
    assert rows[0]["status"] == "truncated" and rows[0]["outbound"] is True
    assert rows[1]["status"] == "ok" and rows[1]["outbound"] is True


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
        use_channel_router=False,
        router_model_names=set(),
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
# 协议边界：默认关闭基线；不受支持渠道保持 LiteLLM 并明确标注。
# ---------------------------------------------------------------------------


def test_native_disabled_default_keeps_litellm(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, observed = provider
    observed["script"] = [{}]
    result = run_native(
        tmp_path, base, 'assert GeminiAnalyzer().generate_text("hello")\n', native=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1


def test_unsupported_channel_falls_back_to_litellm_with_label(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    """legacy 配置（无 model_list 条目）下原生拒绝接管的渠道走 LiteLLM 且日志标注。"""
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
        records.append(record.getMessage())

capture = _Capture(level=logging.WARNING)
logging.getLogger().addHandler(capture)
text = GeminiAnalyzer().generate_text("hello")
assert text, text
labels = [m for m in records if "native" in m.lower() and "openai/fixture" in m]
assert labels, records
''',
        legacy=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert observed["count"] == 1  # 请求经 LiteLLM 直连路径到达回环供应商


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
            "frames": [_content_frame("OK-STREAM"), _finish_frame(), _usage_frame()],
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
''',
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert_native_active(result)
    assert observed["count"] == 2  # 基础探测 + stream 能力探测，都走原生边界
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
assert "LiteLLM" in result["message"], result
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
    # 混合别名：任一部署不可接管 → 整个别名保持 LiteLLM。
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


def test_request_build_maps_entry_params_and_extra_body() -> None:
    from src.llm.native_transport import (
        NativeDeployment,
        build_chat_completions_request,
    )

    deployment = NativeDeployment(
        alias="openai/glm-5.3",
        wire_model="glm-5.3",
        api_base="https://gw.example/v4",
        api_key="k-secret",
        extra_headers={"X-Fixture-Trace": "1"},
        entry_params={
            "reasoning_effort": "high",
            "extra_body": {"chat_template_kwargs": {"enable_thinking": True}},
        },
    )
    url, headers, body = build_chat_completions_request(
        deployment,
        {
            "model": "openai/glm-5.3",
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 128,
            "temperature": 0.3,
            "timeout": 12.0,  # litellm 专属，不外发
            "extra_body": {"thinking": {"type": "enabled"}},
        },
    )
    assert url == "https://gw.example/v4/chat/completions"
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
        api_base="https://api.kimi.com/coding/v1",
        api_key="k",
        entry_params={
            "reasoning_effort": "low",
            "allowed_openai_params": ["reasoning_effort"],
        },
    )
    _, _, kimi_body = build_chat_completions_request(
        kimi, {"messages": [], "temperature": 0.2}
    )
    assert kimi_body["reasoning_effort"] == "low"

    # allowed_openai_params 未放行 → 不外发。
    gated = NativeDeployment(
        alias="openai/x",
        wire_model="x",
        api_base="https://x/v1",
        api_key="k",
        entry_params={"reasoning_effort": "high", "allowed_openai_params": ["top_p"]},
    )
    _, _, gated_body = build_chat_completions_request(gated, {"messages": []})
    assert "reasoning_effort" not in gated_body


def test_minimax_profile_semantics_preserved_through_native_build() -> None:
    """MiniMax-M3.1-Flash 的 reasoning/温度语义经原生构造保持不变。"""
    from src.llm.generation_params import apply_minimax_reasoning_params
    from src.llm.native_transport import (
        NativeDeployment,
        build_chat_completions_request,
    )

    deployment = NativeDeployment(
        alias="openai/MiniMax-M3.1-Flash",
        wire_model="MiniMax-M3.1-Flash",
        api_base="https://api.minimax.chat/v1",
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
    _, _, body = build_chat_completions_request(deployment, call_kwargs)
    # 与 LiteLLM openai 兼容路径一致：extra_body 顶层合并进请求体。
    assert body["thinking"] == {"type": "adaptive"}
    assert body["reasoning_effort"] == "low"
    assert body["temperature"] == 0.2
