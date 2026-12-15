# -*- coding: utf-8 -*-
"""表单式报告端点共用的 SSE 事件流封装（#137）。

政策排雷与产业链报告共用：有界长任务提交、事件 JSON 编码（UTF-8 中文）、
等待期心跳、``done`` / ``error`` 终态结束、限时清理。各路由保留自己的请求校验、
队列 / 回调与异常映射。心跳间隔需配合 nginx ``proxy_read_timeout``（读超时应覆盖
心跳间隔；具体调优值见各报告文档）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, AsyncIterator, Callable, Dict

from src.services.task_queue import try_submit_long_task

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_S = 30.0
CLEANUP_WAIT_S = 5.0

SSE_RESPONSE_HEADERS: Dict[str, str] = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",  # nginx 关缓冲，配合 proxy_read_timeout
    "Connection": "keep-alive",
}


def _encode(event: Dict[str, Any]) -> str:
    return "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"


async def report_event_stream(
    run_sync: Callable[[], None],
    queue: "asyncio.Queue[Dict[str, Any]]",
    *,
    log_tag: str,
) -> AsyncIterator[str]:
    """消费 ``queue`` 中的事件并以 SSE 输出，等待期发心跳。

    ``run_sync`` 提交到有界长任务线程池：池满立即输出 error 事件并结束；
    收到 ``done`` / ``error`` 终态后结束响应，并在 ``CLEANUP_WAIT_S`` 内
    等待执行线程收尾（超时/取消静默放过，仅异常清理错误记 debug 日志）。
    心跳与清理间隔直接读模块常量，测试可 monkeypatch 缩短。
    """
    fut_sync = try_submit_long_task(run_sync)
    if fut_sync is None:
        yield _encode({"type": "error", "message": "长任务线程池已满，请稍后重试"})
        return
    fut = asyncio.wrap_future(fut_sync)
    last_event_time = time.time()
    try:
        while True:
            try:
                event = await asyncio.wait_for(
                    queue.get(), timeout=HEARTBEAT_INTERVAL_S
                )
            except asyncio.TimeoutError:
                if time.time() - last_event_time >= HEARTBEAT_INTERVAL_S:
                    yield _encode({"type": "heartbeat"})
                continue
            last_event_time = time.time()
            yield _encode(event)
            if event.get("type") in ("done", "error"):
                break
    finally:
        try:
            await asyncio.wait_for(fut, timeout=CLEANUP_WAIT_S)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass
        except Exception as exc:
            logger.debug("%s executor cleanup error (ignored): %s", log_tag, exc)
