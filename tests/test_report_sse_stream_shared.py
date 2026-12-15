# -*- coding: utf-8 -*-
"""两个表单式报告 SSE 入口共用事件流的 API 回归（#137）。

参数化覆盖完整 URL：
- ``POST /api/v1/policy-minesweeper/generate/stream``
- ``POST /api/v1/supply-chain/generate/stream``

场景：
- 等待期间心跳、事件后恢复计时、``done`` 终态结束响应
- 长任务池满：SSE error 事件且生成服务未执行
- 客户端提前断开（直接 ASGI）：响应退出；断开后仍在运行的任务继续占用容量，
  任务结束后容量可供后续请求使用

不跑真实 LLM/网络；长任务执行器为真实 ThreadPoolExecutor，容量隔离为 1。
"""

from __future__ import annotations

import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import api.sse as sse_mod
import src.services.task_queue as task_queue

ROUTES = [
    pytest.param(
        "/api/v1/policy-minesweeper/generate/stream",
        {"stock_code": "600519"},
        "api.v1.endpoints.policy_minesweeper.policy_minesweeper_service",
        id="policy-minesweeper",
    ),
    pytest.param(
        "/api/v1/supply-chain/generate/stream",
        {"topic": "功率半导体供应链"},
        "api.v1.endpoints.supply_chain_reports.supply_chain_report_service",
        id="supply-chain",
    ),
]


def _parse_sse(text: str) -> List[Dict[str, Any]]:
    return [
        json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")
    ]


@pytest.fixture
def app():
    app = FastAPI()
    from api.v1.endpoints.policy_minesweeper import router as pm_router
    from api.v1.endpoints.supply_chain_reports import router as sc_router

    app.include_router(pm_router, prefix="/api/v1/policy-minesweeper")
    app.include_router(sc_router, prefix="/api/v1/supply-chain")
    return app


@pytest.fixture
def client(app, monkeypatch):
    monkeypatch.setattr("src.config.Config.is_agent_available", lambda self: True)
    return TestClient(app)


@pytest.fixture
def fast_sse_timings(monkeypatch):
    """缩短心跳与清理等待，行为契约不变。"""
    monkeypatch.setattr(sse_mod, "HEARTBEAT_INTERVAL_S", 0.05)
    monkeypatch.setattr(sse_mod, "CLEANUP_WAIT_S", 0.2)


@pytest.fixture
def isolated_executor(monkeypatch):
    """真实长任务执行器，容量隔离为 1。"""
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="t-dsa-long")
    monkeypatch.setattr(task_queue, "_long_task_executor", executor)
    monkeypatch.setattr(
        task_queue, "_long_task_semaphore", threading.BoundedSemaphore(1)
    )
    yield executor
    executor.shutdown(wait=True)


# ============================================================
# 心跳 / 事件计时 / done 终态
# ============================================================


def _http_scope(url: str, body: bytes) -> Dict[str, Any]:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": url,
        "raw_path": url.encode("utf-8"),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
        ],
        "client": ("testclient", 123),
        "server": ("testserver", 80),
    }


def _drive_asgi(app, url: str, payload: Dict[str, Any], on_chunk) -> None:
    """直接驱动 ASGI app；``on_chunk(chunk)`` 在每个响应体帧上回调。"""
    body = json.dumps(payload).encode("utf-8")
    scope = _http_scope(url, body)
    state = {"request_sent": False}
    finished = asyncio.Event()

    async def receive():
        if not state["request_sent"]:
            state["request_sent"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        await finished.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            on_chunk(message.get("body", b""))
        if message.get("more_body") is False:
            finished.set()

    async def drive():
        await app(scope, receive, send)

    asyncio.run(asyncio.wait_for(drive(), timeout=30))


@pytest.mark.parametrize("url,payload,service_target", ROUTES)
def test_heartbeat_rewaits_full_interval_after_progress(
    app, monkeypatch, fast_sse_timings, url, payload, service_target
):
    monkeypatch.setattr("src.config.Config.is_agent_available", lambda self: True)
    # 确定性验证「进度之后重新等待一个完整心跳间隔」：包装 asyncio.wait_for，
    # 只拦 Queue.get 协程调用并记录请求的 timeout。看到 thinking 帧后标记
    # 已记录的等待数，心跳帧出现前必须又发起过一次 timeout == 完整
    # HEARTBEAT_INTERVAL_S 的 queue.get 等待（固定周期 / 不重置的实现在
    # 这里会在无新等待的情况下提前发心跳，被直接拒绝）。
    interval = sse_mod.HEARTBEAT_INTERVAL_S
    get_wait_timeouts: List[Any] = []
    orig_wait_for = asyncio.wait_for

    def probing_wait_for(aw: Any, timeout: Any, *args: Any, **kwargs: Any) -> Any:
        if getattr(aw, "cr_code", None) is asyncio.Queue.get.__code__:
            get_wait_timeouts.append(timeout)
        return orig_wait_for(aw, timeout, *args, **kwargs)

    monkeypatch.setattr(asyncio, "wait_for", probing_wait_for)

    heartbeat_seen = threading.Event()
    waits_after_thinking: Dict[str, Any] = {}

    def fake_generate(*, progress_callback, **_kw):
        progress_callback({"type": "thinking"})
        assert heartbeat_seen.wait(timeout=10), "进度之后未观察到重新等待的心跳"
        progress_callback({"type": "done", "report_id": "r1", "status": "success"})
        return {"report_id": "r1"}

    monkeypatch.setattr(f"{service_target}.generate_report", fake_generate)

    frames: List[bytes] = []

    def on_chunk(chunk: bytes) -> None:
        frames.append(chunk)
        if b"thinking" in chunk:
            waits_after_thinking.setdefault("mark", len(get_wait_timeouts))
        elif b"heartbeat" in chunk and "mark" in waits_after_thinking:
            waits_after_thinking.setdefault(
                "waits_at_heartbeat", len(get_wait_timeouts)
            )
            heartbeat_seen.set()

    _drive_asgi(app, url, payload, on_chunk)
    types = [e["type"] for e in _parse_sse(b"".join(frames).decode("utf-8"))]
    assert "thinking" in types
    assert "heartbeat" in types
    assert types[-1] == "done"
    assert types.index("heartbeat") < types.index("done")
    # 进度之后、心跳之前：发起了新的 queue.get 等待且请求完整心跳间隔
    mark = waits_after_thinking["mark"]
    assert waits_after_thinking["waits_at_heartbeat"] > mark, get_wait_timeouts
    assert get_wait_timeouts[mark] == interval, get_wait_timeouts


# ============================================================
# 池满快速拒绝
# ============================================================


@pytest.mark.parametrize("url,payload,service_target", ROUTES)
def test_saturation_rejects_without_running_service(
    client, monkeypatch, isolated_executor, url, payload, service_target
):
    calls: list[int] = []

    def fake_generate(*, progress_callback, **_kw):
        # 若被误执行，仍发出 done 终态，让回归以断言失败而非挂起的方式暴露
        calls.append(1)
        progress_callback({"type": "done", "report_id": "should-not-run"})

    monkeypatch.setattr(f"{service_target}.generate_report", fake_generate)
    with task_queue._long_task_semaphore:  # 占满隔离容量
        resp = client.post(url, json=payload)
    assert resp.status_code == 200
    assert _parse_sse(resp.text) == [
        {"type": "error", "message": "长任务线程池已满，请稍后重试"}
    ]
    assert calls == []


# ============================================================
# 客户端提前断开（直接 ASGI）
# ============================================================


@pytest.mark.parametrize("url,payload,service_target", ROUTES)
def test_client_disconnect_exits_response_and_capacity_recovers(
    app, client, monkeypatch, isolated_executor, fast_sse_timings, url, payload, service_target
):
    task_started = threading.Event()
    release_task = threading.Event()

    def fake_generate(*, progress_callback, **_kw):
        task_started.set()
        progress_callback({"type": "thinking"})
        release_task.wait(timeout=30)  # 断开后仍在运行
        return {}

    monkeypatch.setattr(f"{service_target}.generate_report", fake_generate)

    body = json.dumps(payload).encode("utf-8")
    scope = _http_scope(url, body)
    state = {"request_sent": False}
    first_frame = asyncio.Event()
    sent_frames: List[bytes] = []

    async def receive():
        if not state["request_sent"]:
            state["request_sent"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        # send() 看到首个进度帧后，客户端才断开
        await first_frame.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            chunk = message.get("body", b"")
            sent_frames.append(chunk)
            if b"thinking" in chunk:
                first_frame.set()

    async def drive():
        await app(scope, receive, send)

    try:
        # 客户端断开后响应正常退出（StreamingResponse 收到 disconnect 取消流）
        asyncio.run(asyncio.wait_for(drive(), timeout=30))
        assert any(b"thinking" in f for f in sent_frames)
        assert task_started.is_set()

        # 断开后仍在运行的任务继续占用容量：后续请求池满快速拒绝。
        # 用有界 ASGI 驱动收集响应体：若饱和回归（误执行/排队 fake_generate），
        # 会以超时失败而非无限挂起
        held_frames: List[bytes] = []
        _drive_asgi(app, url, payload, held_frames.append)
        assert _parse_sse(b"".join(held_frames).decode("utf-8")) == [
            {"type": "error", "message": "长任务线程池已满，请稍后重试"}
        ]
    finally:
        release_task.set()

    # 单 worker 执行器：任务线程结束后，真实 permit 归还的 done callback
    # 先于本 barrier 执行——屏障返回即容量确定已归还
    isolated_executor.submit(lambda: None).result(timeout=5)

    # 容量归还后可供后续请求使用
    def fake_generate_again(*, progress_callback, **_kw):
        progress_callback({"type": "done", "report_id": "r2", "status": "success"})
        return {"report_id": "r2"}

    monkeypatch.setattr(f"{service_target}.generate_report", fake_generate_again)
    resp = client.post(url, json=payload)
    assert resp.status_code == 200
    assert _parse_sse(resp.text)[-1]["type"] == "done"
