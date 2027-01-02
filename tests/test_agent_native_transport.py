# -*- coding: utf-8 -*-
"""issue #185：Agent 工具回合与图像识股的原生传输迁移。

全部用例走回环 HTTP/SSE 供应商（ThreadingHTTPServer），不 mock 传输/账本/
名额/聚合层。断言：工具分片聚合与 call id 契约、纯元数据断流后的有界模型
回退、已交付内容后零回退零执行、run 取消与请求级断连的名额归还、逐请求
审计的 Agent 调用契约（无 stock attribution 不带 stock_code）、图像识股
部署自带凭据、不支持协议保持 LiteLLM 与默认传输不变。
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

import pytest


# ---------------------------------------------------------------------------
# 回环供应商：脚本化 SSE/JSON 响应，记录每个物理请求事实。
# ---------------------------------------------------------------------------


@pytest.fixture
def native_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    """Native opt-in 配置 + 可脚本化回环供应商（主/备两个别名 + Vision）。"""
    state: dict[str, Any] = {
        "count": 0,
        "active": 0,
        "requests": [],
        "script_queue": [],
        # 首块后挂住不终结（断连/取消用例）；客户端断开即收尾。
        "stall_after_first": False,
        "first_chunk_event": threading.Event(),
        # 帧间延迟（秒；首帧前不延迟）——闲时窗口内真实间隔用。
        "frame_delay": 0.0,
    }
    lock = threading.Lock()

    class Provider(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - http.server 协议
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            request = json.loads(raw or b"{}")
            auth = self.headers.get("Authorization", "")
            with lock:
                state["count"] += 1
                state["active"] += 1
                state["requests"].append(
                    {"path": self.path, "auth": auth, "body": request}
                )
                behavior = dict(state["script_queue"].pop(0)) if state["script_queue"] else {}
            try:
                if not request.get("stream"):
                    payload = {
                        "id": "fixture", "object": "chat.completion", "created": 0,
                        "model": "fixture",
                        "choices": [{
                            "index": 0, "finish_reason": "stop",
                            "message": {"role": "assistant", "content": behavior.get(
                                "content", '[{"code":"600002","name":"样本","confidence":"high"}]'
                            )},
                        }],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                    }
                    data = json.dumps(payload).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                frames: list[dict[str, Any]] = list(behavior.get("frames") or [])
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                body_extra = int(behavior.get("content_length_extra") or 0)
                if body_extra:
                    # 声明超出实际写出的 Content-Length：对端在声明长度前
                    # 截断（httpx 截断传输失败），区别于不声明长度时的干净 EOF。
                    declared = b"".join(
                        ("data: " + json.dumps({
                            "id": "fixture", "object": "chat.completion.chunk",
                            "created": 0, "model": "fixture", **frame,
                        }) + "\n\n").encode()
                        for frame in frames
                    )
                    if behavior.get("done", True):
                        declared += b"data: [DONE]\n\n"
                    self.send_header("Content-Length", str(len(declared) + body_extra))
                self.end_headers()
                for index, frame in enumerate(frames):
                    frame_gap = float(state.get("frame_delay") or 0)
                    if index > 0 and frame_gap > 0:
                        time.sleep(frame_gap)
                    payload = {
                        "id": "fixture", "object": "chat.completion.chunk",
                        "created": 0, "model": "fixture",
                        **frame,
                    }
                    self.wfile.write(("data: " + json.dumps(payload) + "\n\n").encode())
                    self.wfile.flush()
                if state["stall_after_first"]:
                    state["first_chunk_event"].set()
                    # 挂住直到客户端断开（观测 EOF）或守卫到期。
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline:
                        try:
                            self.connection.settimeout(0.0)
                            if self.connection.recv(1, socket.MSG_PEEK) == b"":
                                return
                        except OSError:
                            pass
                        time.sleep(0.02)
                    return
                if behavior.get("done", True):
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                with lock:
                    state["active"] -= 1

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/v1"
    backup = f"http://127.0.0.1:{server.server_port}/agent-backup/v1"
    vision = f"http://127.0.0.1:{server.server_port}/vision/v1"
    try:
        from src.config import Config
        from src.storage import DatabaseManager

        config = Config()
        config.llm_native_transport = "native"
        config.llm_model_list = [
            {
                "model_name": "openai/fixture",
                "litellm_params": {
                    "model": "openai/fixture", "api_base": base,
                    "api_key": "fixture-primary-key",
                },
            },
            {
                # 备用别名：模型级回退次序（纯元数据断流后）。
                "model_name": "openai/fixture-backup",
                "litellm_params": {
                    "model": "openai/fixture-backup", "api_base": backup,
                    "api_key": "fixture-primary-key",
                },
            },
            {
                "model_name": "openai/fixture-vision",
                "litellm_params": {
                    "model": "openai/fixture-vision", "api_base": vision,
                    "api_key": "vision-deployment-key",
                },
            },
        ]
        config.litellm_model = "openai/fixture"
        config.agent_litellm_model = "openai/fixture"
        config.litellm_fallback_models = ["openai/fixture-backup"]
        config.llm_temperature = 0.3
        config.deep_research_llm_concurrency = 1
        config.vision_model = "openai/fixture-vision"
        monkeypatch.setattr(Config, "_instance", config)
        monkeypatch.setattr(DatabaseManager, "_instance", None)
        database = DatabaseManager(f"sqlite:///{tmp_path / 'native-agent.sqlite'}")
        monkeypatch.setattr(DatabaseManager, "_instance", database)
        monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
        from src.llm import concurrency

        monkeypatch.setattr(concurrency, "_slots", None)
        monkeypatch.setattr(concurrency, "_in_flight", 0)
        yield {"config": config, "base": base, "backup": backup, "vision": vision}, state
    finally:
        server.shutdown()
        server.server_close()
        from src.llm import concurrency

        concurrency._slots = None


def _tool_frames() -> list[dict[str, Any]]:
    """分片工具回合：reasoning 与工具分片交错，arguments 跨帧拼接。

    真实 OpenAI 兼容 wire 形态：工具 name 在首片完整送达，arguments 按
    片段分帧；reasoning delta 可与工具分片交错出现。
    """
    return [
        # reasoning_content 原样回放校验：含首尾空白，聚合不得 strip。
        {"choices": [{"index": 0, "delta": {"role": "assistant", "reasoning_content": "  先想  "}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": "call_native_1", "type": "function",
             "function": {"name": "get_stock_backtest_summary", "arguments": ""}},
        ]}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": "{\"stock"}},
        ]}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "function": {"arguments": "_code\":\"600002\"}"}},
        ]}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]},
        {"choices": [], "usage": {"prompt_tokens": 6, "completion_tokens": 4, "total_tokens": 10}},
    ]


def _audit_rows() -> list[dict[str, Any]]:
    """读取真实 SQLite llm_usage 行（call_type, stock_code, total_tokens）。"""
    from src.storage import DatabaseManager

    rows = DatabaseManager.get_instance().get_llm_usage_records(
        datetime.now() - timedelta(hours=1),
        datetime.now() + timedelta(hours=1),
        limit=200,
    )
    return [
        {
            "call_type": row["call_type"],
            "stock_code": row.get("stock_code"),
            "total_tokens": row["total_tokens"],
        }
        for row in rows
    ]


def test_native_tool_round_aggregates_fragments_usage_and_reasoning_verbatim(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """分片聚合复用既有 builder：call id/name/arguments 正确、reasoning 原样、
    usage 只取供应商尾帧、attempt ok；回放消息保持工具与 reasoning 表示。"""
    env, state = native_env
    state["script_queue"] = [{"frames": _tool_frames()}]
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter(env["config"])
    tools = [{
        "type": "function",
        "function": {
            "name": "get_stock_backtest_summary",
            "parameters": {"type": "object", "properties": {"stock_code": {"type": "string"}}},
        },
    }]
    from src.llm.attempt import ENTRY_AGENT, attempt_scope

    with attempt_scope(ENTRY_AGENT, "step1"):
        response = adapter.call_with_tools(
            [{"role": "user", "content": "查 600002"}], tools
        )
    assert response.provider != "error", response.content
    assert response.finish_reason == "tool_calls"
    # reasoning 原样（含首尾空白），不 strip、不丢。
    assert response.reasoning_content == "  先想  ", response.reasoning_content
    assert len(response.tool_calls) == 1
    call = response.tool_calls[0]
    assert call.id == "call_native_1"
    assert call.name == "get_stock_backtest_summary"
    assert call.arguments == {"stock_code": "600002"}
    # usage 只来自供应商尾帧（显式事实），不来自 builder 估算。
    assert response.usage.get("total_tokens") == 10
    # 回放契约：assistant 消息携带同一 id 与 reasoning，转换后进 wire。
    openai_messages = adapter._convert_messages([
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": call.id, "name": call.name, "arguments": call.arguments,
            }],
            "reasoning_content": response.reasoning_content,
        },
        {"role": "tool", "tool_call_id": call.id, "content": "工具结果"},
    ])
    assistant = next(m for m in openai_messages if m["role"] == "assistant")
    assert assistant["tool_calls"][0]["id"] == "call_native_1"
    assert assistant["reasoning_content"] == "  先想  "
    tool_msg = next(m for m in openai_messages if m["role"] == "tool")
    assert tool_msg["tool_call_id"] == "call_native_1"
    assert len(state["requests"]) == 1
    request = state["requests"][0]
    assert request["body"]["stream"] is True
    assert request["body"]["tools"][0]["function"]["name"] == "get_stock_backtest_summary"
    # 部署未声明 reasoning_effort 时不上送该键。
    assert "reasoning_effort" not in request["body"]


def test_native_metadata_only_drop_falls_back_to_backup_model(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """纯元数据帧后断流：共享预算内按模型回退次序到备用别名并成功。"""
    env, state = native_env
    state["script_queue"] = [
        # 主别名：合法元数据帧后干净 EOF（无终结帧，非完整响应）。
        {"frames": [{"choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}], "done": False},
        # 备用别名：完整文本回合。
        {"frames": [
            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "备份恢复"}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}},
        ]},
    ]
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter(env["config"])
    from src.llm.attempt import ENTRY_AGENT, attempt_scope

    with attempt_scope(ENTRY_AGENT, "step1"):
        response = adapter.call_text([{"role": "user", "content": "hello"}])
    assert response.provider != "error", response.content
    assert response.content == "备份恢复"
    assert response.usage.get("total_tokens") == 5
    assert len(state["requests"]) == 2
    assert state["requests"][0]["path"] == "/v1/chat/completions"
    assert state["requests"][1]["path"] == "/agent-backup/v1/chat/completions"
    rows = [row for row in _audit_rows() if row["call_type"] == "agent"]
    # 备用回合的供应商用量落成审计行（记录按最新在前）。
    assert rows and rows[0]["total_tokens"] == 5


@pytest.mark.parametrize("content_length_extra", [0, 512])
def test_native_same_alias_metadata_eof_advances_same_alias_deployment(
    native_env: tuple[dict[str, Any], dict[str, Any]], content_length_extra: int
) -> None:
    """同别名部署的纯元数据断流：共享预算内推进到同别名下一部署（#194）。

    主别名两个部署（同 model_name 不同 api_base）：首个部署只回角色帧后
    断流，第二个部署健康——Agent 不得只停在首部署报终结证据失败，
    而是逐部署推进并取回备用部署的完整回合。断流形态参数化：不声明长度
    的干净 EOF，与声明 Content-Length 超出实际写出的截断（httpx 截断
    传输失败同归一为可回退 native 错误，#194 审查复现形态）。
    """
    env, state = native_env
    config = env["config"]
    # 备用部署改成与主别名同名：同别名双部署形态。
    config.llm_model_list[1]["model_name"] = config.agent_litellm_model
    config.litellm_fallback_models = []
    state["script_queue"] = [
        # 首部署：合法角色元数据帧后断流（无终结帧，零交付）。
        {
            "frames": [{"choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]}],
            "done": False,
            "content_length_extra": content_length_extra,
        },
        # 同别名第二部署：完整文本回合。
        {"frames": [
            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "同别名恢复"}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}},
        ]},
    ]
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter(config)
    from src.llm.attempt import ENTRY_AGENT, attempt_scope

    with attempt_scope(ENTRY_AGENT, "step1"):
        response = adapter.call_text([{"role": "user", "content": "hello"}], timeout=10)
    assert response.provider != "error", response.content
    assert response.content == "同别名恢复"
    # 两次物理出站都落在同别名的两个部署上。
    assert [row["path"] for row in state["requests"]] == [
        "/v1/chat/completions",
        "/agent-backup/v1/chat/completions",
    ]
    rows = [row for row in _audit_rows() if row["call_type"] == "agent"]
    assert rows and rows[0]["total_tokens"] == 5


def test_native_failed_deployment_usage_stays_isolated_from_winner(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """失败部署的已知用量归属其自身，不并入胜者部署（#194）。

    首部署携带 usage 尾帧后元数据 EOF，备用部署完整成功且无 usage：
    逐 attempt 账本上失败 attempt 保有 total=5 的已知用量，胜者保持
    观测缺席——失败部署的用量不混入胜者。
    """
    env, state = native_env
    config = env["config"]
    config.llm_model_list[1]["model_name"] = config.agent_litellm_model
    config.litellm_fallback_models = []
    state["script_queue"] = [
        {
            "frames": [
                {"choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}]},
                {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 0, "total_tokens": 5}},
            ],
            "done": False,
        },
        {
            "frames": [
                {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "备用独立输出"}, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            ],
        },
    ]
    from src.agent.llm_adapter import LLMToolAdapter
    from src.core.research_run import ResearchRun
    from src.llm.attempt import ENTRY_AGENT, attempt_scope

    run = ResearchRun(timeout_seconds=10)
    with run.bind(), attempt_scope(ENTRY_AGENT, "separate_metadata_usage"):
        result = LLMToolAdapter(config).call_text(
            [{"role": "user", "content": "local separate usage"}], timeout=8
        )
    assert [row["path"] for row in state["requests"]] == [
        "/v1/chat/completions",
        "/agent-backup/v1/chat/completions",
    ]
    assert result.content == "备用独立输出", result
    failed, winner = run.attempts
    assert failed.outbound and winner.outbound
    assert failed.usage_provided
    assert failed.usage_provided.get("total_tokens") == 5, failed
    assert not winner.usage_provided and winner.usage_presence == "absent", winner


@pytest.mark.parametrize("content_length_extra", [0, 512])
def test_native_delivered_tool_delta_drop_ends_without_fallback_or_execution(
    native_env: tuple[dict[str, Any], dict[str, Any]], content_length_extra: int
) -> None:
    """已交付工具 delta 后断流：结构化部分交付终局——零回退、零执行。

    断流形态参数化：干净 EOF 与声明 Content-Length 超出实际写出的截断
    （httpx 截断传输失败），两者都保持部分交付终局优先于回退。
    """
    env, state = native_env
    state["script_queue"] = [
        {
            "done": False,
            "content_length_extra": content_length_extra,
            "frames": [
                {"choices": [{"index": 0, "delta": {"tool_calls": [
                    {"index": 0, "id": "incomplete-native", "type": "function",
                     "function": {"name": "get_stock_backtest_summary", "arguments": "{"}},
                ]}, "finish_reason": None}]},
            ],
        },
    ]
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter(env["config"])
    tools = [{
        "type": "function",
        "function": {"name": "get_stock_backtest_summary", "parameters": {"type": "object"}},
    }]
    from src.llm.attempt import ENTRY_AGENT, attempt_scope

    with attempt_scope(ENTRY_AGENT, "step1"):
        response = adapter.call_with_tools([{"role": "user", "content": "查"}], tools)
    assert response.provider == "error"
    # 结构化部分交付事实进错误文案：工具 delta 已交付（0 文本字符）。
    assert "delivering" in (response.content or "").lower()
    assert "tool deltas" in (response.content or "").lower()
    # 零回退：只有第一次物理出站；分片 arguments 未被解析执行。
    assert len(state["requests"]) == 1


def test_native_run_cancel_mid_read_releases_slot(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """流在途时 owning run 取消：及时终局、名额归还、下一次调用可用。"""
    env, state = native_env
    state["stall_after_first"] = True
    state["script_queue"] = [{"frames": [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "取消前"}, "finish_reason": None}]},
    ]}]
    from src.agent.llm_adapter import LLMToolAdapter
    from src.core.research_run import ResearchRun

    adapter = LLMToolAdapter(env["config"])
    run = ResearchRun(60)

    def cancel_soon() -> None:
        state["first_chunk_event"].wait(timeout=5)
        time.sleep(0.15)
        run.stop("cancelled")

    threading.Thread(target=cancel_soon, daemon=True).start()
    with run.bind():
        response = adapter.call_text([{"role": "user", "content": "hello"}])
    # 既有回退循环语义：停止并入 provider=error 聚合，取消事实保留在文案上。
    assert response.provider == "error"
    assert "取消" in (response.content or "")
    assert run.stop_reason == "cancelled"
    # 名额已归还：并发=1 下同进程内立刻再发一请求应成功。
    state["stall_after_first"] = False
    state["script_queue"] = [{"frames": [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "再次可用"}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]}]
    follow = adapter.call_text([{"role": "user", "content": "hello"}])
    assert follow.content == "再次可用"


def test_native_client_disconnect_probe_closes_stream_and_keeps_no_fallback(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """请求级停止探针（Web SSE 断开）：流及时收尾、无回退出站、名额归还。"""
    env, state = native_env
    state["stall_after_first"] = True
    state["script_queue"] = [{"frames": [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "断开前"}, "finish_reason": None}]},
    ]}]
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter(env["config"])
    stop_flag = threading.Event()
    adapter.bind_stream_stop_check(stop_flag.is_set)

    def disconnect_soon() -> None:
        state["first_chunk_event"].wait(timeout=5)
        time.sleep(0.15)
        stop_flag.set()

    threading.Thread(target=disconnect_soon, daemon=True).start()
    response = adapter.call_text([{"role": "user", "content": "hello"}])
    # 终局：不回退（只有一个物理出站），调用以失败收尾。
    assert response.provider == "error"
    assert len(state["requests"]) == 1
    # 名额已归还：并发=1 下下一次调用正常完成（真实端点逐请求新建实例，
    # 此处解除绑定等价模拟新请求）。
    adapter.bind_stream_stop_check(None)
    state["stall_after_first"] = False
    state["script_queue"] = [{"frames": [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "断开后可用"}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]}]
    follow = adapter.call_text([{"role": "user", "content": "hello"}])
    assert follow.content == "断开后可用"


def test_native_agent_audit_row_keeps_call_shape_without_stock_attribution(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """逐请求审计：Agent 事实行不带 stock attribution（call_type=agent、
    stock_code 为空）；普通报告 attempt 仍显式带 stock_code。"""
    env, state = native_env
    state["script_queue"] = [{"frames": _tool_frames()}]
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter(env["config"])
    from src.llm.attempt import ENTRY_AGENT, attempt_scope

    with attempt_scope(ENTRY_AGENT, "step1"):
        response = adapter.call_with_tools([{"role": "user", "content": "查"}], [])
    assert response.provider != "error"
    rows = [row for row in _audit_rows() if row["call_type"] == "agent"]
    assert rows and rows[0]["total_tokens"] == 10
    assert all(not row["stock_code"] for row in rows)

    # 普通报告 attempt：同一写入口在带 stock attribution 时保持显式 stock_code。
    # （真实生命周期中 admission 从 attempt_stock_code 上下文读入该字段。）
    from src.llm import concurrency
    from src.llm.attempt import ENTRY_ANALYSIS, ModelAttempt

    attempt = ModelAttempt(
        run_id="", entry=ENTRY_ANALYSIS, target_model="openai/fixture",
        wire_model="openai/fixture", outbound=True, stock_code="600519",
        usage_presence="provided",
        usage_provided={"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
    )
    with attempt_scope(ENTRY_ANALYSIS, "report", stock_code="600519"):
        concurrency._persist_attempt_audit(attempt)
    rows = [row for row in _audit_rows() if row["call_type"] == "analysis"]
    assert rows and rows[0]["stock_code"] == "600519"
    assert rows[0]["total_tokens"] == 5


def test_native_vision_uses_deployment_credentials_without_legacy_keys(
    native_env: tuple[dict[str, Any], dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """图像识股原生接管：部署自带凭据，legacy env key 缺席也照常工作；
    legacy litellm 请求方法零调用；图像字节按声明 MIME 原样上送。"""
    env, state = native_env
    import base64
    config = env["config"]
    config.openai_api_keys = []  # Vision 专用 YAML 部署，无 legacy env key。
    config.openai_base_url = None

    # 最小合法 PNG：签名 + 填充（服务端 magic 校验只看签名）。
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"0" * 12
    from src.services.image_stock_extractor import extract_stock_codes_from_image

    state["script_queue"] = [{"content": '[{"code":"600002","name":"样本证券","confidence":"high"}]'}]
    items, _raw = extract_stock_codes_from_image(png_bytes, "image/png")
    assert [code for code, _name, _conf in items] == ["600002"]
    assert len(state["requests"]) == 1
    request = state["requests"][0]
    assert request["path"] == "/vision/v1/chat/completions"
    assert request["auth"] == "Bearer vision-deployment-key"
    assert "stream" not in request["body"]
    content = request["body"]["messages"][0]["content"]
    image_part = next(p for p in content if p.get("type") == "image_url")
    data_url = image_part["image_url"]["url"]
    assert data_url.startswith("data:image/png;base64,")
    assert base64.b64decode(data_url.split(",", 1)[1], validate=True) == png_bytes
    text_part = next(p for p in content if p.get("type") == "text")
    assert "股票代码" in text_part["text"]  # EXTRACT_PROMPT 未改动


def test_unsupported_vision_protocol_rejected_with_one_time_label(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """不支持的原生协议（gemini/）：拒绝请求并记录一次性标签。"""
    env, state = native_env
    config = env["config"]
    config.vision_model = "gemini/gemini-2.0-flash"
    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if "has no supported deployment" in record.getMessage():
                records.append(record)

    handler = _Capture(level=logging.WARNING)
    native_logger = logging.getLogger("src.llm.native_transport")
    native_logger.addHandler(handler)
    try:
        from src.llm.native_transport import resolve_opted_in_native_plan

        seen: set[str] = set()
        assert resolve_opted_in_native_plan(
            "gemini/gemini-2.0-flash", config, labels_seen=seen
        ) is None
        assert records and "gemini" in records[0].getMessage()
        # 同一实例对同一别名不再重复标签。
        assert resolve_opted_in_native_plan(
            "gemini/gemini-2.0-flash", config, labels_seen=seen
        ) is None
        assert len(records) == 1
    finally:
        native_logger.removeHandler(handler)


def test_default_transport_rejects_missing_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """默认原生路径拒绝没有地址的部署。"""
    from src.config import Config
    from src.storage import DatabaseManager

    config = Config()
    assert config.llm_native_transport == "native"
    config.llm_model_list = [
        {
            "model_name": "openai/fixture",
            "litellm_params": {"model": "openai/fixture", "api_key": "k" * 10},
        },
    ]
    config.litellm_model = "openai/fixture"
    config.agent_litellm_model = "openai/fixture"
    config.litellm_fallback_models = []
    config.deep_research_llm_concurrency = 1
    monkeypatch.setattr(Config, "_instance", config)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(
        DatabaseManager, "_instance", DatabaseManager(f"sqlite:///{tmp_path / 'legacy.sqlite'}")
    )
    from src.llm import concurrency

    monkeypatch.setattr(concurrency, "_slots", None)
    monkeypatch.setattr(concurrency, "_in_flight", 0)
    from src.agent.llm_adapter import LLMToolAdapter
    from src.llm.native_transport import resolve_opted_in_native_plan

    assert resolve_opted_in_native_plan("openai/fixture", config) is None
    adapter = LLMToolAdapter(config)
    response = adapter.call_text([{"role": "user", "content": "hello"}])
    assert response.provider == "error"
    assert "No supported native deployment" in (response.content or "")


def test_native_pre_stopped_request_sends_zero_outbound(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """请求级停止先于调用：零物理出站，调用以失败收尾（不重试不回退）。"""
    env, state = native_env
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter(env["config"])
    stopped = threading.Event()
    stopped.set()
    adapter.bind_stream_stop_check(stopped.is_set)
    response = adapter.call_text([{"role": "user", "content": "本地重放"}], timeout=4)
    assert response.provider == "error"
    assert state["count"] == 0


def test_native_queued_stop_exits_promptly_without_dispatch(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """排队等待中请求关闭：及时退出排队（名额仍被占用），获准后零出站。"""
    env, state = native_env
    from src.agent.llm_adapter import LLMToolAdapter
    from src.llm import concurrency

    adapter = LLMToolAdapter(env["config"])
    stopped = threading.Event()
    adapter.bind_stream_stop_check(stopped.is_set)
    permit = concurrency._get_slots()
    result: list[Any] = []
    assert permit.acquire(blocking=False)
    worker = threading.Thread(
        target=lambda: result.append(
            adapter.call_text([{"role": "user", "content": "排队重放"}], timeout=4)
        )
    )
    worker.start()
    try:
        time.sleep(0.25)
        # 名额被占：worker 仍在排队，零出站。
        assert state["count"] == 0 and worker.is_alive()
        stopped.set()
        time.sleep(0.25)
        # 排队中的 worker 必须在名额释放前就以失败终局。
        finished_while_queued = not worker.is_alive()
    finally:
        permit.release()
        worker.join(timeout=5)
    assert result and result[0].provider == "error"
    assert finished_while_queued and state["count"] == 0, (
        finished_while_queued,
        state["count"],
    )


def test_native_first_response_window_bounds_stalled_stream(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """header+首帧共享首帧窗口：header 已到、首帧不来的流按首帧窗口及时
    终局（而不是耗尽 overall 共享预算）。"""
    env, state = native_env
    config = env["config"]
    config.llm_stream_first_chunk_timeout = 0.1
    config.litellm_fallback_models = []
    state["stall_after_first"] = True
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter(config)
    begin = time.monotonic()
    reply = adapter.call_text([{"role": "user", "content": "首帧挂住"}], timeout=1.7)
    elapsed = time.monotonic() - begin
    assert reply.provider == "error"
    assert state["count"] == 1
    assert elapsed < 0.9, round(elapsed, 3)


def test_native_idle_window_bounds_gap_after_first_frame(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """首帧之后的读间隔按闲时窗口终局：首帧窗口宽、闲时窗口紧的配置下，
    挂住的流不会等满首帧窗口。"""
    env, state = native_env
    config = env["config"]
    config.llm_stream_first_chunk_timeout = 2.0
    config.llm_stream_idle_chunk_timeout = 0.3
    config.litellm_fallback_models = []
    state["stall_after_first"] = True
    state["script_queue"] = [{"frames": [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "帧后挂住"}, "finish_reason": None}]},
    ]}]
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter(config)
    begin = time.monotonic()
    reply = adapter.call_text([{"role": "user", "content": "闲时挂住"}])
    elapsed = time.monotonic() - begin
    assert reply.provider == "error"
    assert state["count"] == 1
    assert elapsed < 1.5, round(elapsed, 3)


def test_native_caller_budget_bounds_stream_overall(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """调用方预算是硬上界：窗口（首帧/闲时）都比预算宽时，overall 按调用
    方预算及时终局。"""
    env, state = native_env
    config = env["config"]
    config.llm_stream_first_chunk_timeout = 10.0
    config.llm_stream_idle_chunk_timeout = 30.0
    config.litellm_fallback_models = []
    state["stall_after_first"] = True
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter(config)
    begin = time.monotonic()
    reply = adapter.call_text([{"role": "user", "content": "预算上界"}], timeout=0.4)
    elapsed = time.monotonic() - begin
    assert reply.provider == "error"
    assert state["count"] == 1
    assert elapsed < 1.0, round(elapsed, 3)


def test_native_post_first_delay_inside_idle_completes(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """首帧窗口紧于闲时窗口时，首帧之后的真实间隔（< 闲时窗口）必须成功：
    body 逐读不被发送期首帧上限卡死（post-header 读上限放宽被采纳）。"""
    env, state = native_env
    config = env["config"]
    config.llm_stream_first_chunk_timeout = 0.3
    config.llm_stream_idle_chunk_timeout = 5.0
    config.litellm_fallback_models = []
    state["frame_delay"] = 1.0
    state["script_queue"] = [{"frames": [
        {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "前半"}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"content": "后半"}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]}]
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter(config)
    begin = time.monotonic()
    reply = adapter.call_text([{"role": "user", "content": "帧间真实间隔"}])
    elapsed = time.monotonic() - begin
    assert reply.provider != "error", reply.content
    assert reply.content == "前半后半"
    assert state["count"] == 1
    assert elapsed >= 0.9, round(elapsed, 3)


def test_native_done_without_finish_does_not_replay_meaningful_tool_delta(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """[DONE] 无供应商 finish（或终结后聚合载荷非法）而已交付工具 delta：
    结构化部分交付终局——零回退、零执行，元数据-only 才允许回退。"""
    env, state = native_env
    state["script_queue"] = [
        {"frames": [{
            "choices": [{"index": 0, "delta": {"tool_calls": [
                {"index": 0, "id": "unfinished_tool", "type": "function",
                 "function": {"name": "get_stock_backtest_summary", "arguments": "{"}},
            ]}, "finish_reason": None}],
        }]},
        {"frames": [{
            "choices": [{"index": 0, "delta": {"content": "不该出现的备份"}, "finish_reason": "stop"}],
        }]},
    ]
    from src.agent.llm_adapter import LLMToolAdapter

    adapter = LLMToolAdapter(env["config"])
    tools = [{
        "type": "function",
        "function": {"name": "get_stock_backtest_summary",
                     "parameters": {"type": "object"}},
    }]
    response = adapter.call_with_tools(
        [{"role": "user", "content": "query"}], tools, timeout=5,
    )
    assert state["count"] == 1, (state["count"], response.provider, response.content)
    assert response.provider == "error"
    assert not response.tool_calls
    from src.llm.attempt import last_attempt

    assert last_attempt.get().status == "parse_error"


def test_native_late_503_after_stop_cannot_dispatch_litellm_fallback(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """请求关闭后主别名迟到 503：跨协议（LiteLLM 备用别名）零新出站。

    主别名重定向到独立的慢 503 供应商；探针在主请求在途时置位。回退循环
    的下一别名是 anthropic/LiteLLM 协议——已关闭的请求不得再派发任何
    物理请求。"""
    env, state = native_env
    seen = threading.Event()
    stopped = threading.Event()
    release = threading.Event()

    class Slow503Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - http.server 协议
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            seen.set()
            assert release.wait(4)
            self.send_error(503, "delayed local model failure")

    primary = ThreadingHTTPServer(("127.0.0.1", 0), Slow503Provider)
    primary.daemon_threads = True
    threading.Thread(target=primary.serve_forever, daemon=True).start()
    try:
        from src.agent.llm_adapter import LLMToolAdapter

        config = env["config"]
        config.llm_model_list[0]["litellm_params"]["api_base"] = (
            f"http://127.0.0.1:{primary.server_port}/v1"
        )
        config.llm_model_list[1]["litellm_params"]["model"] = (
            "anthropic/claude-3-5-sonnet-20241022"
        )
        adapter = LLMToolAdapter(config)
        adapter.bind_stream_stop_check(stopped.is_set)
        result: list[Any] = []
        worker = threading.Thread(
            target=lambda: result.append(
                adapter.call_text([{"role": "user", "content": "迟到 503"}], timeout=5)
            )
        )
        worker.start()
        assert seen.wait(3)
        stopped.set()
        release.set()
        worker.join(timeout=7)
        assert result and result[0].provider == "error"
        assert state["count"] == 0, (
            state["count"],
            [item["path"] for item in state["requests"]],
        )
    finally:
        release.set()
        primary.shutdown()
        primary.server_close()


def test_native_dribbled_headers_do_not_extend_first_window(
    native_env: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """逐字节滴灌的半截 header 不能重置首帧窗口：绝对单调截止按配置窗口
    终结（而不是按滴灌节奏拖满共享预算）；传输收敛后名额归还、后续调用
    立即可用（无重叠供应商/名额复用）。"""
    import time as time_module

    env, state = native_env

    class DribbleHeadersProvider(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - http.server 协议
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                self.wfile.write(b"HTTP/1.1 200 OK\r\nX-Slow:")
                self.wfile.flush()
                for _ in range(22):
                    self.wfile.write(b" a")
                    self.wfile.flush()
                    time_module.sleep(0.045)
                self.wfile.write(b"\r\nContent-Length: 0\r\n\r\n")
                self.wfile.flush()
            except OSError:
                pass

    primary = ThreadingHTTPServer(("127.0.0.1", 0), DribbleHeadersProvider)
    primary.daemon_threads = True
    threading.Thread(target=primary.serve_forever, daemon=True).start()
    try:
        from src.agent.llm_adapter import LLMToolAdapter

        config = env["config"]
        config.llm_model_list[0]["litellm_params"]["api_base"] = (
            f"http://127.0.0.1:{primary.server_port}/v1"
        )
        config.llm_stream_first_chunk_timeout = 0.18
        config.litellm_fallback_models = []
        adapter = LLMToolAdapter(config)
        begin = time.monotonic()
        answer = adapter.call_text(
            [{"role": "user", "content": "滴灌 header"}], timeout=0.5
        )
        elapsed = time.monotonic() - begin
        assert answer.provider == "error"
        assert elapsed < 0.75, round(elapsed, 3)
        # 名额已归还：主别名恢复后同一进程内立即再发应成功（无名额泄漏，
        # 无与已终结请求重叠的出站）。
        config.llm_model_list[0]["litellm_params"]["api_base"] = env["base"]
        state["script_queue"] = [{"frames": [
            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "再次可用"}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        ]}]
        follow = adapter.call_text([{"role": "user", "content": "hello"}])
        assert follow.content == "再次可用"
    finally:
        primary.shutdown()
        primary.server_close()


def test_native_stopped_call_with_late_connect_sends_zero_outbound(
    native_env: tuple[dict[str, Any], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """stop 后迟到的连接不得产生任何物理出站（spec185 lateconnect 序列）。

    真实回环序列：getaddrinfo 阻塞使连接无法完成 → 请求级停止在 header
    等待期收尾（零出站、名额归还）→ 解析器放行后连接才迟到完成——按
    httpx 官方 trace 契约（完成事件的流对象在 ``info["return_value"]``）
    立即 shutdown，写前栅栏在 header 字节写出前中止 send：供应商零请求、
    无悬挂泵线程。零出站断言落在被测的 GuardProvider 自身（do_POST 入口
    置位事件），请求 URL 已覆盖到该服务器，native_env 主服务器计数与本次
    出站无关。"""
    env, _ = native_env
    entered = threading.Event()
    release = threading.Event()
    guard_hit = threading.Event()

    real_getaddrinfo = socket.getaddrinfo

    def held_resolver(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host == "127.0.0.1" and not release.is_set():
            entered.set()
            release.wait(4)
        return real_getaddrinfo(host, port, *args, **kwargs)

    class GuardProvider(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - http.server 协议
            # 零出站的直接证据：任何到达本供应商的 POST 都置位。
            guard_hit.set()
            self.rfile.read(int(self.headers.get("Content-Length", 0)))

    primary = ThreadingHTTPServer(("127.0.0.1", 0), GuardProvider)
    primary.daemon_threads = True
    threading.Thread(target=primary.serve_forever, daemon=True).start()
    try:
        from src.agent.llm_adapter import LLMToolAdapter
        from src.llm import concurrency

        config = env["config"]
        config.llm_model_list[0]["litellm_params"]["api_base"] = (
            f"http://127.0.0.1:{primary.server_port}/v1"
        )
        config.litellm_fallback_models = []
        monkeypatch.setattr(socket, "getaddrinfo", held_resolver)
        stopped = threading.Event()
        adapter = LLMToolAdapter(config)
        adapter.bind_stream_stop_check(stopped.is_set)
        orig_threads = set(threading.enumerate())
        result: list[Any] = []
        worker = threading.Thread(
            target=lambda: result.append(
                adapter.call_text([{"role": "user", "content": "迟到连接"}], timeout=6)
            )
        )
        worker.start()
        # 连接阻塞在解析器上：请求在途、供应商零请求。
        assert entered.wait(3)
        stopped.set()
        worker.join(timeout=4)
        # 停止在 header 等待期收尾：worker 失败终局、名额归还、供应商零请求。
        assert result and result[0].provider == "error"
        assert concurrency._in_flight == 0
        assert not guard_hit.is_set()
        # 解析器放行：迟到的连接完成即被 shutdown，写前栅栏拦截字节。
        release.set()
        end = time.monotonic() + 2
        while time.monotonic() < end and any(
            thread.name == "native-transport-pump"
            for thread in threading.enumerate()
            if thread not in orig_threads
        ):
            time.sleep(0.02)
        live_pumps = [
            thread.name
            for thread in threading.enumerate()
            if thread.name == "native-transport-pump" and thread not in orig_threads
        ]
        assert not live_pumps, live_pumps
        # 供应商零请求：迟到连接零物理出站的直接证据（GuardProvider 自身）。
        assert not guard_hit.is_set()
    finally:
        release.set()
        primary.shutdown()
        primary.server_close()


@pytest.mark.parametrize("header_sent", [False, True])
def test_native_request_stop_after_outbound_reports_cancelled_in_flight(
    native_env: tuple[dict[str, Any], dict[str, Any]],
    header_sent: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stop_after_outbound(native_env, header_sent, monkeypatch)


def test_native_request_stop_with_paused_reader(
    native_env: tuple[dict[str, Any], dict[str, Any]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stop_after_outbound(native_env, True, monkeypatch, pause_reader=True)


def _stop_after_outbound(
    native_env: tuple[dict[str, Any], dict[str, Any]],
    header_sent: bool,
    monkeypatch: pytest.MonkeyPatch,
    *,
    pause_reader: bool = False,
) -> None:
    """请求级停止（无 run 上下文）且物理出站已成：账本落 cancelled_in_flight。

    同一静默 header 夹具参数化两种真实形态：响应 header 未到（header 等
    待期停止，负分支用供应商 latch 定相位）与 header 已到但无任何 SSE 块
    （流消费期停止，相位由真实 ``NativeStreamIterator.__next__`` 入口的
    spy Event 确定——委托原实现，不替换传输/响应，两相位与调度无关）。
    两处的分类（send 失败路径 ``_fail_attempt`` 与流消费 ``_LimitedStream``）
    必须一致：outbound 事实成立即取消在途，不得误标 provider_error；泵
    线程及时退出、名额归还。"""
    import socket as socket_module

    env, state = native_env
    seen = threading.Event()
    stopped = threading.Event()
    drained = threading.Event()
    latch = threading.Event()
    answers: list[Any] = []
    attempts: list[Any] = []

    requests: list[str] = []
    reader_open: list[bool] = []
    if pause_reader:
        # 模拟 shutdown 唤醒后读线程尚未重新获得调度。真实 recv 和 join
        # 均照常执行，核对调用方等待回收时没有抢先关闭仍在读取的 fd。
        reading = threading.Event()
        joining = threading.Event()
        headers = bytearray()
        recv = socket_module.socket.recv
        join = threading.Thread.join

        def observed_recv(sock: socket.socket, *args: Any) -> bytes:
            if threading.current_thread().name != "native-transport-pump":
                return recv(sock, *args)
            if not headers.endswith(b"\r\n\r\n"):
                data = recv(sock, *args)
                headers.extend(data)
                return data
            reading.set()
            try:
                return recv(sock, *args)
            finally:
                reader_open.append(joining.wait(1) and sock.fileno() >= 0)

        def observed_join(thread: threading.Thread, timeout: float | None = None) -> None:
            if thread.name == "native-transport-pump":
                joining.set()
            join(thread, timeout)

        monkeypatch.setattr(socket_module.socket, "recv", observed_recv)
        monkeypatch.setattr(threading.Thread, "join", observed_join)

    class Provider(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - http.server 协议
            requests.append(self.path)
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if header_sent:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.flush()
            self.connection.settimeout(0.04)
            seen.set()
            while not latch.is_set():
                try:
                    if self.connection.recv(1, socket_module.MSG_PEEK) == b"":
                        drained.set()
                        return
                except TimeoutError:
                    continue
                except OSError:
                    drained.set()
                    return

    primary = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    primary.daemon_threads = True
    threading.Thread(target=primary.serve_forever, daemon=True).start()
    try:
        from src.agent.llm_adapter import LLMToolAdapter
        from src.llm import concurrency
        from src.llm.attempt import last_attempt

        config = env["config"]
        config.llm_model_list[0]["litellm_params"]["api_base"] = (
            f"http://127.0.0.1:{primary.server_port}/v1"
        )
        config.llm_stream_first_chunk_timeout = 4
        config.litellm_fallback_models = []
        next_entered = threading.Event()
        if header_sent:
            from src.llm.native_transport import NativeStreamIterator

            original_next = NativeStreamIterator.__next__

            def spying_next(iterator: NativeStreamIterator) -> dict[str, Any]:
                # spy：只观测真实 __next__ 的进入时刻并委托原实现。
                next_entered.set()
                return original_next(iterator)

            monkeypatch.setattr(NativeStreamIterator, "__next__", spying_next)
        orig_threads = set(threading.enumerate())
        adapter = LLMToolAdapter(config)
        adapter.bind_stream_stop_check(stopped.is_set)

        def call() -> None:
            answers.append(
                adapter.call_text([{"role": "user", "content": "静默 header"}], timeout=6)
            )
            attempts.append(last_attempt.get())

        worker = threading.Thread(target=call)
        worker.start()
        assert seen.wait(3)
        if header_sent:
            # 确定性握手：流消费已真实进入 __next__ 后再置停止。
            assert next_entered.wait(3)
        if pause_reader:
            assert reading.wait(3)
        stopped.set()
        worker.join(timeout=2)
        live_pumps = [
            thread
            for thread in threading.enumerate()
            if thread not in orig_threads and thread.name == "native-transport-pump"
        ]
        assert answers and answers[0].provider == "error"
        assert concurrency._in_flight == 0
        assert len(attempts) == 1 and attempts[0] is not None
        assert attempts[0].outbound is True
        assert attempts[0].status == "cancelled_in_flight"
        assert not live_pumps and drained.wait(0.12), (
            [thread.name for thread in live_pumps],
            drained.is_set(),
        )
        assert len(requests) == 1 and state["count"] == 0
        if pause_reader:
            assert reader_open == [True]
    finally:
        latch.set()
        primary.shutdown()
        primary.server_close()


@pytest.mark.parametrize(("first", "expected"), [("kimi-k3.1-pro", None), ("kimi-k2.6", 1.0)])
def test_agent_restores_requested_temperature_after_alias_failover(
    native_env: tuple[dict[str, Any], dict[str, Any]], first: str, expected: float | None,
) -> None:
    """The first deployment's fixed or omitted temperature must not leak to the second."""
    from src.agent.llm_adapter import LLMToolAdapter

    env, state = native_env
    config = env["config"]
    config.litellm_fallback_models = []
    for row, model in zip(config.llm_model_list, (first, "other")):
        row["model_name"] = config.agent_litellm_model
        row["litellm_params"].update(model=f"openai/{model}", temperature=0.41)
    state["script_queue"] = [{"frames": [{"choices": []}], "done": False}, {"frames": _tool_frames()}]
    response = LLMToolAdapter(config).call_completion(
        [{"role": "user", "content": "hi"}], tools=[], temperature=0.23,
    )
    assert response.provider != "error"
    primary, backup = [request["body"] for request in state["requests"]]
    assert (primary["model"], primary.get("temperature")) == (first, expected)
    assert (backup["model"], backup["temperature"]) == ("other", 0.23)


@pytest.mark.parametrize(("wire", "expected"), [
    ("kimi-k2.6", 1.0),
    ("kimi-k3.1-pro", None),
    ("gpt-5", None),
    ("custom", 0.2),
])
def test_agent_generation_params_follow_wire_model(native_env, wire: str, expected: float | None) -> None:
    from src.agent.llm_adapter import LLMToolAdapter

    env, state = native_env
    config = env["config"]
    config.llm_model_list[0]["litellm_params"]["model"] = f"openai/{wire}"
    state["script_queue"] = [{"frames": _tool_frames()}]
    response = LLMToolAdapter(config).call_completion([{"role": "user", "content": "hi"}], tools=[], temperature=0.2)
    assert response.provider != "error"
    [request] = state["requests"]
    assert request["body"]["model"] == wire
    if expected is None:
        assert "temperature" not in request["body"]
    else:
        assert request["body"]["temperature"] == expected


@pytest.mark.parametrize("second_id", ["call_native_1", "   ", 7])
def test_bad_tool_identity_is_not_executable_or_replayed(native_env, second_id: object) -> None:
    from src.agent.llm_adapter import LLMToolAdapter

    env, state = native_env
    frames = _tool_frames()
    frames[1]["choices"][0]["delta"]["tool_calls"].append({
        "index": 1, "id": second_id, "type": "function",
        "function": {"name": "get_stock_backtest_summary", "arguments": "{}"},
    })
    state["script_queue"] = [{"frames": frames}]
    response = LLMToolAdapter(env["config"]).call_with_tools(
        [{"role": "user", "content": "test"}],
        [{"type": "function", "function": {"name": "get_stock_backtest_summary"}}],
    )
    assert response.provider == "error"
    assert not response.tool_calls
    assert len(state["requests"]) == 1
    from src.llm.attempt import last_attempt

    assert last_attempt.get().status == "parse_error"


def test_agent_text_uses_deployed_gpt_policy(native_env) -> None:
    from src.agent.llm_adapter import LLMToolAdapter

    env, state = native_env
    config = env["config"]
    config.llm_model_list[0]["litellm_params"]["model"] = "openai/gpt-6.3-astra"
    state["script_queue"] = [{"frames": [
        {"choices": [{"delta": {"content": "answer"}, "finish_reason": "stop"}]},
    ], "done": False}]
    result = LLMToolAdapter(config).call_text([{"role": "user", "content": "hi"}], max_tokens=128)
    assert result.content == "answer"
    [request] = state["requests"]
    assert request["body"]["max_completion_tokens"] == 128
    assert "temperature" not in request["body"]
    assert "max_tokens" not in request["body"]


def _run_tools(config: Any, executed: list[str], history: list[dict[str, Any]]) -> Any:
    from src.agent.llm_adapter import LLMToolAdapter
    from src.agent.runner import run_agent_loop
    from src.agent.tools.registry import ToolDefinition, ToolParameter, ToolRegistry

    registry = ToolRegistry()

    def lookup(stock_code: str) -> str:
        executed.append(stock_code)
        return "sample data"

    registry.register(ToolDefinition("get_stock_backtest_summary", "sample", [
        ToolParameter("stock_code", "string", "stock")
    ], lookup))
    return run_agent_loop(
        messages=history + [{"role": "user", "content": "查询"}],
        tool_registry=registry, llm_adapter=LLMToolAdapter(config),
        max_steps=3, max_wall_clock_seconds=10,
    )


@pytest.mark.parametrize("invalid", [
    None, False, "0", -1, "duplicate", "arguments", "empty", "length", "length_then_success", "filter_then_success",
    "function", "nonfinite", "overflow", "type", "finish", "error_finish", "unknown_finish", "choice", "text_choice",
])
def test_invalid_fragment_never_executes_or_replays(native_env, invalid: object) -> None:
    env, state = native_env
    frames = _tool_frames()
    calls = frames[1]["choices"][0]["delta"]["tool_calls"]
    if invalid == "duplicate":
        calls.append({**calls[0], "index": 1, "function": {"name": "other", "arguments": "{}"}})
    elif invalid == "arguments":
        frames[3]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = ""
    elif invalid == "type":
        calls[0]["type"] = "invalid"
    elif invalid == "unknown_finish":
        frames[4]["choices"][0]["finish_reason"] = "unknown"
    elif invalid in ("finish", "error_finish"):
        frames[4]["choices"][0]["finish_reason"] = True if invalid == "finish" else "error"
    elif invalid == "function":
        calls.append({"index": 0, "function": "invalid"})
    elif invalid == "overflow":
        frames[3]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = '_code":1e999}'
    elif invalid == "nonfinite":
        frames[3]["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = '_code":NaN}'
    elif invalid == "text_choice":
        frames[0]["choices"][0].update(index="invalid", delta={"content": "partial"})
    elif invalid == "choice":
        frames[1]["choices"][0]["index"] = "invalid"
    elif invalid == "empty":
        del frames[2:4]
    elif invalid in ("length_then_success", "filter_then_success"):
        reason = "length" if invalid == "length_then_success" else "content_filter"
        frames.insert(4, {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]})
    elif invalid == "length":
        frames[4]["choices"][0]["finish_reason"] = "length"
    elif invalid is None:
        calls[0].pop("index")
    else:
        calls[0]["index"] = invalid
    state["script_queue"] = [{"frames": frames}]
    executed: list[str] = []
    result = _run_tools(env["config"], executed, [])
    assert not result.success
    assert executed == []
    assert state["count"] == 1


@pytest.mark.parametrize("reason", [True, "error", "failed", "cancelled", "canceled", " "])
def test_agent_rejects_error_after_text_without_replay(
    native_env: tuple[dict[str, Any], dict[str, Any]], reason: object,
) -> None:
    """Delivered text cannot turn an invalid or failed completion into a successful answer."""
    env, state = native_env
    state["script_queue"] = [{"frames": [
        {"choices": [{"delta": {"content": "partial"}, "finish_reason": reason}]},
    ]}]
    result = _run_tools(env["config"], [], [])
    assert not result.success
    assert state["count"] == 1


@pytest.mark.parametrize("route", ["same", "model", "account"])
def test_runner_preserves_only_paired_tool_history(native_env, route: str) -> None:
    env, state = native_env
    config = env["config"]
    frames = _tool_frames()
    frames[1]["choices"][0]["delta"]["tool_calls"][0]["extra_content"] = {"opaque": "private"}
    if route == "same":
        frames[1]["choices"][0]["delta"]["tool_calls"].append({
            "index": 1, "id": "second", "type": "function",
            "function": {"name": "get_stock_backtest_summary", "arguments": '{"stock_code":"'},
        })
        frames[2]["choices"][0]["delta"]["tool_calls"].insert(0, {
            "index": 1, "function": {"arguments": '600001"}'},
        })
    if route == "account":
        backup = config.llm_model_list[1]
        backup["model_name"] = config.agent_litellm_model
        backup["litellm_params"].update(model=config.agent_litellm_model, api_key="fixture-second", api_base=env["base"])
        config.litellm_fallback_models = []
    state["script_queue"] = [{"frames": frames}]
    if route != "same":
        state["script_queue"].append({"frames": [{"choices": [{"delta": {"role": "assistant"}}]}], "done": False})
    state["script_queue"].append({"frames": [{"choices": [{"delta": {"content": "answer"}, "finish_reason": "stop"}]}]})
    executed: list[str] = []
    old = {"_trace_provider": "openai", "_trace_model": "openai/older"}
    result = _run_tools(config, executed, [
        {"role": "assistant", "content": None, "tool_calls": [{"id": "old", "name": "echo", "arguments": {}}], **old},
        {"role": "tool", "tool_call_id": "old", "content": "private", **old},
        {"role": "tool", "tool_call_id": "orphan", "content": "orphan"},
    ])
    assert result.success, result.error
    assert sorted(executed) == (["600001", "600002"] if route == "same" else ["600002"])
    assert state["count"] == (2 if route == "same" else 3)
    sent = state["requests"][-1]["body"]["messages"]
    [assistant] = [m for m in sent if m["role"] == "assistant"]
    ids = [tc["id"] for tc in assistant["tool_calls"]]
    assert ids == (["call_native_1", "second"] if route == "same" else ["call_native_1"])
    assert sorted(m["tool_call_id"] for m in sent if m["role"] == "tool") == ids
    assert assistant.get("reasoning_content") == ("  先想  " if route == "same" else None)
    assert assistant["tool_calls"][0].get("extra_content") == ({"opaque": "private"} if route == "same" else None)
    assert "_dsa_deployment" not in json.dumps(sent)
    if route == "account":
        assert state["requests"][-1]["auth"] == "Bearer fixture-second"


def test_invalid_sibling_blocks_the_whole_agent_alias(native_env) -> None:
    from src.agent.llm_adapter import LLMToolAdapter

    env, state = native_env
    config = env["config"]
    config.litellm_fallback_models = []
    sibling = config.llm_model_list[1]
    sibling["model_name"] = config.agent_litellm_model
    sibling["litellm_params"]["unsupported_fixture"] = True
    result = LLMToolAdapter(config).call_text([{"role": "user", "content": "test"}])
    assert result.provider == "error"
    assert state["count"] == 0


def test_unbound_summary_and_manual_fallback_do_not_double_bill(
    native_env: tuple[dict[str, Any], dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.agent import chat_context
    from src.agent.llm_adapter import LLMToolAdapter
    from src.llm.attempt import last_attempt
    from src.storage import get_db
    from tests.test_chat_context import _add_messages, _config

    env, state = native_env
    state["script_queue"] = [
        {"frames": [
            {"choices": [{"index": 0, "delta": {"content": "摘要"}, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}},
        ]} for _ in range(2)
    ]
    adapter = LLMToolAdapter(env["config"])
    adapter.call_text([{"role": "user", "content": "direct"}])
    prior = last_attempt.get()
    assert prior is not None and prior.usage_record_id is not None
    _add_messages(get_db(), "compression", [
        ("user", "u1"), ("assistant", "a1"), ("user", "u2"), ("assistant", "a2"), ("user", "u3"),
    ])
    monkeypatch.setattr(chat_context, "estimate_messages_tokens", lambda *a, **k: 999999)
    chat_context.build_visible_chat_history("compression", adapter, _config(trigger=1))
    assert get_db().get_conversation_summary("compression") is not None
    assert last_attempt.get() is prior
    assert state["count"] == 2
    assert [(r["call_type"], r["total_tokens"]) for r in _audit_rows()] == [("agent", 5)] * 2


@pytest.mark.parametrize("response_cap,budget,phase", [(0.35, 4.0, "response_total"), (4.0, 0.35, "call_budget")])
def test_agent_without_research_run_enforces_smaller_deadline_and_audits_timeout(
    native_env, response_cap, budget, phase,
):
    from src.agent.llm_adapter import LLMToolAdapter
    from src.llm.attempt import ENTRY_AGENT, attempt_scope, last_attempt
    from src.storage import get_db, LLMUsage

    env, state = native_env
    config = env["config"]
    config.llm_stream_response_timeout = response_cap
    config.litellm_fallback_models = []
    state["stall_after_first"] = True
    state["script_queue"] = [{"frames": [{"choices": [{"index": 0, "delta": {"content": "started"}}]}]}]
    with attempt_scope(ENTRY_AGENT, "step1", stock_code="300209"):
        start = time.monotonic()
        reply = LLMToolAdapter(config).call_with_tools([{"role": "user", "content": "test"}], [], timeout=budget)
        assert time.monotonic() - start < 2.0
    assert reply.provider == "error"
    attempt = last_attempt.get()
    assert attempt.outbound and attempt.timeout_phase == phase
    assert len(_audit_rows()) == state["count"] == 1
    with get_db().get_session() as session:
        audit = session.get(LLMUsage, attempt.usage_record_id)
        assert audit.stock_code == "300209" and audit.normalized_total_tokens is None
        assert audit.cache_observation == "no_usage"


def test_luna_template_limits_tools_but_preserves_smaller_explicit_budget(native_env):
    from pathlib import Path
    import yaml
    from src.agent.llm_adapter import LLMToolAdapter

    env, state = native_env
    config = env["config"]
    template = Path(__file__).resolve().parents[1] / "docs/examples/litellm_luna.example.yaml"
    entry = next(e for e in yaml.safe_load(template.read_text())["model_list"] if e["model_name"] == "luna-agent")
    entry["litellm_params"].update(api_base=env["base"], api_key="fixture-primary-key")
    config.llm_model_list = [entry]
    config.agent_litellm_model = config.litellm_model = entry["model_name"]
    config.litellm_fallback_models = []
    adapter = LLMToolAdapter(config)
    messages = [{"role": "user", "content": "test"}]
    tools = [{"type": "function", "function": {"name": "probe", "parameters": {"type": "object"}}}]
    state["script_queue"] = [{"frames": _tool_frames()}] * 2
    adapter.call_with_tools(messages, tools, timeout=5)
    adapter.call_text(messages, max_tokens=3000, timeout=5)
    bodies = [r["body"] for r in state["requests"]]
    assert [b["max_completion_tokens"] for b in bodies] == [8192, 3000]
    assert all("max_tokens" not in b for b in bodies)


@pytest.mark.parametrize("use_tools", [False, True])
def test_agent_implicit_budget_uses_adapter_snapshot(native_env, use_tools):
    import copy
    from src.agent.llm_adapter import LLMToolAdapter

    env, state = native_env
    config = copy.copy(env["config"])
    config.llm_stream_response_timeout = 0.35
    config.litellm_fallback_models = []
    state["stall_after_first"] = True
    adapter = LLMToolAdapter(config)
    started = time.monotonic()
    messages = [{"role": "user", "content": "test"}]
    reply = adapter.call_with_tools(messages, []) if use_tools else adapter.call_text(messages)
    assert time.monotonic() - started < 2 and reply.provider == "error"
    assert len(_audit_rows()) == state["count"] == 1
    assert "_agent_response_cap" not in state["requests"][0]["body"]


def test_tool_queue_timeout_does_not_reclassify_parent_response(native_env):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    from src.agent.llm_adapter import LLMToolAdapter
    from src.llm.attempt import attempt_collector, last_attempt
    from src.patches.eastmoney_patch import request_deadline

    env, state = native_env
    env["config"].litellm_fallback_models = []
    state["script_queue"] = [{"frames": _tool_frames()}]
    adapter = LLMToolAdapter(env["config"])
    messages = [{"role": "user", "content": "test"}]

    def nested_tool():
        request_deadline.set(time.monotonic() - 1)
        assert adapter.call_text(messages).provider == "error"
        return last_attempt.get()

    attempts = []
    token = attempt_collector.set(attempts)
    try:
        assert adapter.call_with_tools(messages, []).tool_calls
        parent = last_attempt.get()
        assert parent is not None and parent.usage_record_id is not None
        with ThreadPoolExecutor(max_workers=1) as pool:
            child = pool.submit(copy_context().run, nested_tool).result(timeout=5)
        assert last_attempt.get() is parent and parent.status == "ok"
        assert child is None
        assert len(attempts) == 2 and attempts[1].status == "queue_timeout"
        assert not attempts[1].outbound and attempts[1].usage_record_id is None
        assert len(_audit_rows()) == state["count"] == 1
    finally:
        attempt_collector.reset(token)


@pytest.mark.parametrize("outer,cap,phase", [(0.5, 10, "call_budget"), (10, 0.5, "response_total")])
def test_nested_text_timeout_uses_effective_deadline(native_env, outer, cap, phase):
    from src.agent.llm_adapter import LLMToolAdapter
    from src.llm.attempt import last_attempt
    from src.patches.eastmoney_patch import request_deadline

    env, state = native_env
    config = env["config"]
    config.llm_stream_response_timeout = cap
    config.litellm_fallback_models = []
    state["stall_after_first"] = True
    state["script_queue"] = [{"frames": [{"choices": [{"index": 0, "delta": {"content": "started"}}]}]}]
    token = request_deadline.set(time.monotonic() + outer)
    try:
        result = LLMToolAdapter(config).call_text([{"role": "user", "content": "test"}])
    finally:
        request_deadline.reset(token)
    assert result.provider == "error" and last_attempt.get().timeout_phase == phase
    assert len(_audit_rows()) == state["count"] == 1
