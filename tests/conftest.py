# -*- coding: utf-8 -*-
"""Pytest compatibility hooks."""

from __future__ import annotations

import os

# litellm import 默认处于 DEV 模式并执行 load_dotenv()：本机开发 .env（含真实
# 凭据与 choice profile）会被注入测试进程，绕过 ENV_FILE=empty.env 的确定性隔
# 离，并使 data_source_contract 等配置语义在批量运行中漂移（同一测试单跑与组
# 合跑结果不同）。测试进程停用该加载；仓库自身的 setup_env/ENV_FILE 加载路径
# 不受影响。setdefault 尊重外部显式设置。
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")

# litellm 初始化默认联网拉取模型价格表（BerriAI/litellm model_prices json），
# 造成收集期出站。沿上方 LITELLM_MODE 的 setdefault 惯例启用随包快照，
# 仅影响 pytest 进程；价格表下载行为本身由 litellm 自身测试覆盖。
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "true")

import asyncio
import concurrent.futures
import time
import threading
from collections.abc import Awaitable, Callable
from contextvars import copy_context
from functools import wraps
from typing import Any, Iterator, List, TypeVar

import pytest
from warnings import warn

import anyio.to_thread
import fastapi.testclient
import httpx
import starlette.testclient
from anyio._backends import _asyncio

T = TypeVar("T")

_original_call_soon_threadsafe = asyncio.BaseEventLoop.call_soon_threadsafe


async def _shutdown_default_executor_inline(
    self: asyncio.BaseEventLoop,
    timeout: float | None = None,
) -> None:
    """Avoid lost wakeups while asyncio.run() tears down test-only executors."""
    del timeout
    executor = getattr(self, "_default_executor", None)
    if executor is None:
        return
    self._executor_shutdown_called = True
    self._default_executor = None
    executor.shutdown(wait=True)


def _call_soon_threadsafe_with_extra_wakeup(
    self: asyncio.BaseEventLoop,
    callback,
    *args,
    context=None,
):
    """Wake the selector again for sandboxed test runs where the first wake is lost."""
    handle = _original_call_soon_threadsafe(self, callback, *args, context=context)
    write_to_self = getattr(self, "_write_to_self", None)
    if callable(write_to_self):
        write_to_self()
        threading.Timer(0.001, write_to_self).start()
    return handle


asyncio.BaseEventLoop.call_soon_threadsafe = _call_soon_threadsafe_with_extra_wakeup
asyncio.BaseEventLoop.shutdown_default_executor = _shutdown_default_executor_inline


async def _run_sync_via_asyncio_to_thread(
    func: Callable[..., T],
    *args: Any,
    abandon_on_cancel: bool = False,
    cancellable: bool | None = None,
    limiter: Any = None,
) -> T:
    """Use asyncio's executor path when AnyIO worker queues miss wakeups."""
    del abandon_on_cancel, limiter
    if cancellable is not None:
        warn(
            "The `cancellable=` keyword argument to `anyio.to_thread.run_sync` is "
            "deprecated since AnyIO 4.1.0; use `abandon_on_cancel=` instead",
            DeprecationWarning,
            stacklevel=2,
        )
    future: concurrent.futures.Future[T] = concurrent.futures.Future()
    context = copy_context()

    def runner() -> None:
        try:
            future.set_result(context.run(func, *args))
        except BaseException as exc:
            future.set_exception(exc)

    threading.Thread(target=runner, name="pytest-anyio-worker", daemon=True).start()
    while not future.done():
        await asyncio.sleep(0.001)
    return future.result()


def _wait_for_cross_thread_result(loop: asyncio.AbstractEventLoop, future: concurrent.futures.Future[T]) -> T:
    write_to_self = getattr(loop, "_write_to_self", None)
    while not future.done():
        if callable(write_to_self):
            write_to_self()
        time.sleep(0.001)
    return future.result()


def _run_sync_from_thread_with_wakeup(
    cls,
    func: Callable[..., T],
    args: tuple[Any, ...],
    token: object,
) -> T:
    @wraps(func)
    def wrapper() -> None:
        try:
            _asyncio.set_current_async_library("asyncio")
            future.set_result(func(*args))
        except BaseException as exc:
            future.set_exception(exc)
            if not isinstance(exc, Exception):
                raise

    loop = token or _asyncio.threadlocals.current_token.native_token
    if loop.is_closed():
        raise _asyncio.RunFinishedError
    future: concurrent.futures.Future[T] = concurrent.futures.Future()
    loop.call_soon_threadsafe(wrapper)
    return _wait_for_cross_thread_result(loop, future)


def _run_async_from_thread_with_wakeup(
    cls,
    func: Callable[..., Awaitable[T]],
    args: tuple[Any, ...],
    token: object,
) -> T:
    loop = token or _asyncio.threadlocals.current_token.native_token
    if loop.is_closed():
        raise _asyncio.RunFinishedError
    context = copy_context()
    context.run(_asyncio.set_current_async_library, "asyncio")
    future = context.run(asyncio.run_coroutine_threadsafe, func(*args), loop=loop)
    return _wait_for_cross_thread_result(loop, future)


anyio.to_thread.run_sync = _run_sync_via_asyncio_to_thread
_asyncio.AsyncIOBackend.run_sync_from_thread = classmethod(_run_sync_from_thread_with_wakeup)
_asyncio.AsyncIOBackend.run_async_from_thread = classmethod(_run_async_from_thread_with_wakeup)


class _ThreadlessTestClient:
    """Small TestClient replacement that avoids AnyIO's cross-thread portal."""

    __test__ = False  # Not a pytest test class

    def __init__(
        self,
        app,
        base_url: str = "http://testserver",
        raise_server_exceptions: bool = True,
        follow_redirects: bool = True,
        **_: Any,
    ) -> None:
        self.app = app
        self.base_url = base_url
        self.raise_server_exceptions = raise_server_exceptions
        self.follow_redirects = follow_redirects
        self.cookies = httpx.Cookies()
        self._lifespan_ctx = None
        self._lifespan_enter_count = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._async_client: httpx.AsyncClient | None = None

    def _get_lifespan_context(self):
        return getattr(getattr(self.app, "router", None), "lifespan_context", None)

    def _build_async_client(self, follow_redirects: bool) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(
            app=self.app,
            raise_app_exceptions=self.raise_server_exceptions,
        )
        return httpx.AsyncClient(
            transport=transport,
            base_url=self.base_url,
            follow_redirects=follow_redirects,
            cookies=self.cookies,
        )

    def __enter__(self):
        if self._lifespan_enter_count == 0:
            self._loop = asyncio.new_event_loop()
            lifespan_context = self._get_lifespan_context()
            if callable(lifespan_context):
                self._lifespan_ctx = lifespan_context(self.app)
                self._loop.run_until_complete(self._lifespan_ctx.__aenter__())
            self._async_client = self._build_async_client(self.follow_redirects)
        self._lifespan_enter_count += 1
        return self

    def __exit__(self, *args: Any) -> None:
        if self._lifespan_enter_count == 0:
            return None

        self._lifespan_enter_count -= 1
        if self._lifespan_enter_count == 0 and self._loop is not None:
            try:
                async def _close() -> None:
                    if self._async_client is not None:
                        await self._async_client.aclose()
                    if self._lifespan_ctx is not None:
                        await self._lifespan_ctx.__aexit__(*args)

                self._loop.run_until_complete(_close())
            finally:
                self._lifespan_ctx = None
                self._async_client = None
                self._loop.close()
                self._loop = None
        return None

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        follow_redirects = kwargs.pop("follow_redirects", self.follow_redirects)
        kwargs.pop("allow_redirects", None)

        if self._lifespan_enter_count > 0 and self._loop is not None and self._async_client is not None:
            response = self._loop.run_until_complete(
                self._async_client.request(method, url, follow_redirects=follow_redirects, **kwargs)
            )
            self.cookies = httpx.Cookies(self._async_client.cookies)
            return response

        async def _send() -> httpx.Response:
            async with self._build_async_client(follow_redirects) as client:
                response = await client.request(method, url, **kwargs)
                self.cookies = httpx.Cookies(client.cookies)
                return response

        return asyncio.run(_send())

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PATCH", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PUT", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("DELETE", url, **kwargs)

    def head(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("HEAD", url, **kwargs)


fastapi.testclient.TestClient = _ThreadlessTestClient
starlette.testclient.TestClient = _ThreadlessTestClient



# ---------- 离线出站守卫（opt-in，非 autouse） ----------
# 仅本轮已核实曾真实出站的用例显式挂载（@pytest.mark.usefixtures）。全局启用
# 会让历史漏标用例全红，故保持显式挂载；后续核实到新场景时在对应用例追加。
# HTTP 三客户端边界 + 非 loopback socket（pytdx 等 raw socket 路径，AF_UNIX/
# 非 IP 地址放行）:记录后立即失败，不伪装成功；teardown 断言零外联。

@pytest.fixture
def offline_egress_guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    import socket
    from urllib.parse import urlsplit

    # loopback 判定单一来源（HTTP 与 socket 边界共用）：伪前缀（如
    # "127.example.com"）不匹配、不触发 DNS。
    from tests._network_guard import _is_loopback

    leaks: List[str] = []

    def _record(sink: str, host: str) -> None:
        leaks.append(f"{sink}:{host}")
        raise AssertionError(f"offline egress guard: unexpected outbound request ({leaks[-1]})")

    def _guarded_http(client_cls: Any, attr: str, sink: str) -> None:
        original = getattr(client_cls, attr)

        def guarded(self: Any, method: Any, url: Any, *args: Any, **kwargs: Any) -> Any:
            try:
                host = urlsplit(str(url)).hostname
            except ValueError:
                host = None
            if host and not _is_loopback(host):
                _record(sink, host)
            return original(self, method, url, *args, **kwargs)

        monkeypatch.setattr(client_cls, attr, guarded)

    for module_name, client_name, attr, sink in (
        ("requests", "Session", "request", "requests"),
        ("httpx", "Client", "request", "httpx"),
        ("curl_cffi.requests", "Session", "request", "curl_cffi"),
    ):
        try:
            module = __import__(module_name, fromlist=[client_name])
            _guarded_http(getattr(module, client_name), attr, sink)
        except ImportError:
            continue

    original_connect = socket.socket.connect

    def guarded_connect(self: socket.socket, address: Any) -> Any:
        # 本地 Unix 域套接字（str/bytes path）按 family 放行；INET 系地址的
        # loopback 判定复用 tests/_network_guard.py 的实现——字符串非 IP
        # hostname（任意外部 DNS）一律视为外联，不放行。
        if getattr(self, "family", None) == socket.AF_UNIX:
            return original_connect(self, address)
        if _is_loopback(address):
            return original_connect(self, address)
        _record("socket", str(address[0] if isinstance(address, tuple) else address))

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)

    yield

    assert not leaks, f"unexpected external network access: {leaks}"

@pytest.fixture
def financial_sample_date(monkeypatch):
    """仅固定 2026 财务样本的报告期探测与披露时钟，不改交易日历或超时计时。"""
    from datetime import date
    from tests.ifind_daily_testutil import SPECIALIST_ANCHOR

    class SampleDate(date):
        @classmethod
        def today(cls):
            return cls.fromordinal(SPECIALIST_ANCHOR.toordinal())

    monkeypatch.setattr("data_provider.ifind_http_daily_adapter._date", SampleDate)
    monkeypatch.setattr("data_provider.choice_adapter.date", SampleDate)


@pytest.fixture
def financial_sample_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """固定 2025 年报样本的时效判定基准，不影响交易日历或超时计时。"""
    from datetime import datetime, timezone
    from tests.ifind_daily_testutil import SPECIALIST_ANCHOR

    class SampleClock(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz == timezone.utc:
                return cls.combine(SPECIALIST_ANCHOR, cls.min.time(), tzinfo=tz)
            return super().now(tz)

    monkeypatch.setattr("data_provider.base.datetime", SampleClock)
