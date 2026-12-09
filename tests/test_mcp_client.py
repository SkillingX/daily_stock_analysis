"""MCP cancellation is checked after initialization and at HTTP dispatch."""
import asyncio
from contextlib import asynccontextmanager
from time import monotonic

import httpx
import pytest

from src.core.research_run import ResearchRun, ResearchStopped
from src.services.mcp_client import apply_mcp_request_deadline, call_mcp_tool


@pytest.mark.parametrize("modern", [False, True])
@pytest.mark.parametrize("scope_mode", ["bind", "specialty_scope"])
def test_cancellation_during_mcp_initialize_does_not_call_tool_and_closes_session(monkeypatch, modern, scope_mode):
    """run.bind 与深研联动 standalone_specialty_scope（窄父回调）两形态同一取消契约：
    initialize 内取消 → call_tool 不发；窄形态不恢复来源上下文。"""
    import mcp
    from mcp.client import streamable_http
    from src.core.research_run import parent_cancel_check, standalone_specialty_scope
    from time import monotonic as _monotonic
    run = ResearchRun(5)
    operations = []

    @asynccontextmanager
    async def legacy_transport(endpoint, *, headers, timeout, terminate_on_close):
        operations.append("transport_open")
        try:
            yield (None, None, None)
        finally:
            operations.append("transport_close")

    @asynccontextmanager
    async def modern_transport(endpoint, *, http_client, terminate_on_close):
        operations.append("transport_open")
        assert http_client.event_hooks["request"]
        try:
            yield (None, None, None)
        finally:
            operations.append("transport_close")

    class Session:
        def __init__(self, *args):
            pass

        async def __aenter__(self):
            operations.append("session_open")
            return self

        async def __aexit__(self, *args):
            operations.append("session_close")

        async def initialize(self):
            operations.append("initialize")
            run.stop("cancelled")

        async def call_tool(self, *args):
            pytest.fail("Cancellation during initialize must not dispatch the tool")

    monkeypatch.setattr(streamable_http, "streamable_http_client", modern_transport if modern else legacy_transport, raising=False)
    monkeypatch.setattr(mcp, "ClientSession", Session)

    def _assert_no_deep_research_identity():
        # 窄形态不恢复来源上下文（standalone scope 清 current_research 的既有语义）
        if scope_mode == "specialty_scope":
            from src.core.research_run import current_research

            assert current_research.get() is None

    if scope_mode == "bind":
        with run.bind(), pytest.raises(ResearchStopped):
            asyncio.run(call_mcp_tool("https://fixture.invalid/mcp", "test-only", "fixture", {}, timeout_seconds=5))
        assert operations == ["transport_open", "session_open", "initialize", "session_close", "transport_close"]
    else:
        with standalone_specialty_scope(run, _monotonic() + 4):
            assert parent_cancel_check.get() is not None  # 窄回调是现有 check seam 的取消源
            with pytest.raises(ResearchStopped):
                asyncio.run(call_mcp_tool("https://fixture.invalid/mcp", "test-only", "fixture", {}, timeout_seconds=5))
        _assert_no_deep_research_identity()
        assert operations == ["transport_open", "session_open", "initialize", "session_close", "transport_close"]


@pytest.mark.parametrize("scope_mode", ["bind", "specialty_scope"])
def test_mcp_http_hook_rechecks_run_before_each_dispatch(scope_mode):
    """HTTP 派发钩子同一取消契约：run.bind 与窄父回调两形态，取消后抛 ResearchStopped。"""
    from src.core.research_run import standalone_specialty_scope
    from time import monotonic as _monotonic
    run = ResearchRun(5)
    request = httpx.Request("POST", "https://fixture.invalid/mcp")
    if scope_mode == "bind":
        with run.bind():
            asyncio.run(apply_mcp_request_deadline(request, deadline=_monotonic() + 5))
            run.stop("cancelled")
            with pytest.raises(ResearchStopped):
                asyncio.run(apply_mcp_request_deadline(request, deadline=_monotonic() + 5))
    else:
        with standalone_specialty_scope(run, _monotonic() + 5):
            asyncio.run(apply_mcp_request_deadline(request, deadline=_monotonic() + 5))
            run.stop("cancelled")
            with pytest.raises(ResearchStopped):
                asyncio.run(apply_mcp_request_deadline(request, deadline=_monotonic() + 5))
