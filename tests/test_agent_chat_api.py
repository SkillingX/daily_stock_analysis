# -*- coding: utf-8 -*-
"""Agent chat history API regressions."""

import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from api.app import create_app
from src.agent.executor import AgentExecutor
from src.agent.llm_adapter import LLMResponse, ToolCall
from src.agent.tools.registry import ToolDefinition, ToolParameter, ToolRegistry
from src.config import Config
from src.storage import DatabaseManager


def teardown_function() -> None:
    DatabaseManager.reset_instance()
    Config.reset_instance()


def test_chat_session_messages_api_does_not_expose_provider_trace(tmp_path: Path) -> None:
    DatabaseManager.reset_instance()
    Config.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'trace.db'}")
    session_id = "api-trace-hidden"
    user_id = db.save_conversation_message(session_id, "user", "visible question")
    assistant_id = db.save_conversation_message(session_id, "assistant", "visible answer")
    db.save_agent_provider_turn(
        session_id=session_id,
        run_id="run-hidden",
        provider="deepseek",
        model="deepseek/deepseek-chat",
        anchor_user_message_id=user_id,
        anchor_assistant_message_id=assistant_id,
        messages=[
            {
                "role": "assistant",
                "content": "checking",
                "reasoning_content": "SECRET_REASONING",
                "tool_calls": [{"id": "call_1", "name": "echo", "arguments": {}}],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "SECRET_TOOL_RESULT"},
        ],
        contains_reasoning=True,
        contains_tool_calls=True,
        contains_thinking_blocks=False,
        must_roundtrip=True,
        estimated_tokens=10,
    )

    with patch("api.middlewares.auth.is_auth_enabled", return_value=False):
        client = TestClient(create_app(static_dir=tmp_path / "static"))
        response = client.get(f"/api/v1/agent/chat/sessions/{session_id}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["session_id"] == session_id
    assert [(msg["role"], msg["content"]) for msg in payload["messages"]] == [
        ("user", "visible question"),
        ("assistant", "visible answer"),
    ]
    assert "SECRET_REASONING" not in response.text
    assert "SECRET_TOOL_RESULT" not in response.text
    assert "tool_calls" not in response.text


def test_agent_chat_forwards_stock_context_to_executor(tmp_path: Path) -> None:
    executor = MagicMock()
    executor.chat.return_value = SimpleNamespace(
        success=True,
        content="ok",
        error=None,
    )
    config = SimpleNamespace(is_agent_available=lambda: True)

    with patch("api.middlewares.auth.is_auth_enabled", return_value=False):
        with patch("api.v1.endpoints.agent.get_config", return_value=config):
            with patch("api.v1.endpoints.agent._build_executor", return_value=executor):
                client = TestClient(create_app(static_dir=tmp_path / "static"))
                response = client.post(
                    "/api/v1/agent/chat",
                    json={
                        "message": "如果不考虑 TTM 呢",
                        "session_id": "s1",
                        "context": {
                            "stock_code": "600519",
                            "stock_name": "匿名标的",
                        },
                    },
                )

    assert response.status_code == 200
    kwargs = executor.chat.call_args.kwargs
    assert kwargs["message"] == "如果不考虑 TTM 呢"
    assert kwargs["session_id"] == "s1"
    assert kwargs["context"]["stock_code"] == "600519"
    assert kwargs["context"]["stock_name"] == "匿名标的"


def test_agent_chat_stream_forwards_stock_context_to_executor(tmp_path: Path) -> None:
    executor = MagicMock()
    executor.chat.return_value = SimpleNamespace(
        success=True,
        content="ok",
        error=None,
        total_steps=1,
    )
    config = SimpleNamespace(is_agent_available=lambda: True)

    with patch("api.middlewares.auth.is_auth_enabled", return_value=False):
        with patch("api.v1.endpoints.agent.get_config", return_value=config):
            with patch("api.v1.endpoints.agent._build_executor", return_value=executor):
                client = TestClient(create_app(static_dir=tmp_path / "static"))
                response = client.post(
                    "/api/v1/agent/chat/stream",
                    json={
                        "message": "如果不考虑 TTM 呢",
                        "session_id": "s1",
                        "context": {
                            "stock_code": "600519",
                            "stock_name": "匿名标的",
                        },
                    },
                )

    assert response.status_code == 200
    assert '"type": "done"' in response.text
    kwargs = executor.chat.call_args.kwargs
    assert kwargs["message"] == "如果不考虑 TTM 呢"
    assert kwargs["session_id"] == "s1"
    assert kwargs["context"]["stock_code"] == "600519"
    assert kwargs["context"]["stock_name"] == "匿名标的"


def _parse_sse_events(text: str) -> list[dict]:
    events = []
    for line in text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[len("data: "):]))
    return events


def test_agent_chat_stream_tool_terminal_states_and_session_recovery(tmp_path: Path) -> None:
    """#174 真实执行链路：同名并发乱序、零行成功与结构化失败、SSE 终态与重开恢复。

    实际 executor / runner / registry / 会话数据库 / SSE 路由，仅脚本化模型
    输出与工具生产者边界（后者按 search_stock_news 的真实失败/零行契约形状）。
    """
    DatabaseManager.reset_instance()
    Config.reset_instance()
    DatabaseManager(db_url=f"sqlite:///{tmp_path / 'terminal.db'}")
    session_id = "s-term-174"

    gate = threading.Event()
    llm_calls: list[list[dict]] = []

    def _call_with_tools(messages, _tool_decls, **_kwargs):
        llm_calls.append([dict(m) for m in messages])
        if len(llm_calls) == 1:
            return LLMResponse(
                content="Gathering data.",
                tool_calls=[
                    ToolCall(id="call_a", name="search_stock_news", arguments={"stock_code": "600519"}),
                    ToolCall(id="call_b", name="search_stock_news", arguments={"stock_code": "000001"}),
                ],
                usage={"total_tokens": 10},
                provider="openai",
            )
        return LLMResponse(
            content="两条检索一成一败，结论已按实际证据给出。",
            tool_calls=[],
            usage={"total_tokens": 10},
            provider="openai",
        )

    def _search(stock_code):
        if stock_code == "600519":
            gate.wait(timeout=5.0)
            return {
                "query": "600519 新闻",
                "success": False,
                "error_category": "provider_error",
                "error": "search failed (token=sk-secret0123456789abcdef)",
                "attempts": [],
            }
        return {"query": "000001 新闻", "success": True, "articles": []}

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="search_stock_news",
            description="news search fixture",
            parameters=[ToolParameter(name="stock_code", type="string", description="code")],
            handler=_search,
        )
    )
    adapter = MagicMock()
    adapter._config = MagicMock()
    adapter.call_with_tools.side_effect = _call_with_tools
    executor = AgentExecutor(registry, adapter, max_steps=3)

    config = SimpleNamespace(is_agent_available=lambda: True)
    releaser = threading.Timer(0.3, gate.set)
    releaser.start()
    try:
        with patch("api.middlewares.auth.is_auth_enabled", return_value=False):
            with patch("api.v1.endpoints.agent.get_config", return_value=config):
                with patch("api.v1.endpoints.agent._build_executor", return_value=executor):
                    with patch(
                        "src.agent.executor.build_agent_chat_context_bundle",
                        return_value=SimpleNamespace(context_messages=[], diagnostics={}),
                    ):
                        client = TestClient(create_app(static_dir=tmp_path / "static"))
                        response = client.post(
                            "/api/v1/agent/chat/stream",
                            json={"message": "帮我看看这两只股票的新闻检索情况", "session_id": session_id},
                        )
    finally:
        releaser.join()

    assert response.status_code == 200
    events = _parse_sse_events(response.text)

    starts = [e for e in events if e.get("type") == "tool_start"]
    dones = [e for e in events if e.get("type") == "tool_done"]
    assert [e["call_id"] for e in starts] == ["call_a", "call_b"]
    # 完成乱序：快调用 B 先完成，慢调用 A 后完成
    assert [e["call_id"] for e in dones] == ["call_b", "call_a"]
    by_id = {e["call_id"]: e for e in dones}
    # 成功零行仍成功
    assert by_id["call_b"]["success"] is True
    assert by_id["call_b"]["status"] == "success"
    # 结构化失败带脱敏可读终态，不携带原始输入
    assert by_id["call_a"]["success"] is False
    assert by_id["call_a"]["status"] == "failed"
    # 公共文案只含固定短语与白名单类别码，不携带生产者自由错误文本
    assert by_id["call_a"]["message"] == "工具执行失败（provider_error）"
    assert "sk-secret0123456789abcdef" not in by_id["call_a"]["message"]
    assert "search failed" not in by_id["call_a"]["message"]
    assert "stock_code" not in json.dumps(by_id["call_a"], ensure_ascii=False)
    assert events[-1]["type"] == "done" and events[-1]["success"] is True

    # 模型得到按原调用顺序、带正确 tool_call_id 的合法回填
    tool_messages = [m for m in llm_calls[1] if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_messages] == ["call_a", "call_b"]
    assert json.loads(tool_messages[0]["content"])["success"] is False
    assert json.loads(tool_messages[1]["content"])["articles"] == []

    # 新客户端重开会话：摘要终态与实时一致，无原始输入 / 敏感串 / provider trace
    with patch("api.middlewares.auth.is_auth_enabled", return_value=False):
        reopen_client = TestClient(create_app(static_dir=tmp_path / "static"))
        reopened = reopen_client.get(f"/api/v1/agent/chat/sessions/{session_id}")

    assert reopened.status_code == 200
    assert "sk-secret0123456789abcdef" not in reopened.text
    assert "600519" not in reopened.text and "000001" not in reopened.text
    assert "tool_calls" not in reopened.text and "_trace_provider" not in reopened.text
    messages = reopened.json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    summary = messages[-1].get("steps_summary")
    assert summary is not None
    assert [step["call_id"] for step in summary] == ["call_b", "call_a"]
    assert summary[0]["status"] == "success"
    assert summary[1]["status"] == "failed"
    # 恢复摘要携带端点同款本地化别名，重开视图无需再猜工具名（复审）
    assert summary[0]["display_name"] == "搜索股票新闻"
    assert summary[1]["message"] == by_id["call_a"]["message"]
