# -*- coding: utf-8 -*-
"""深研行情来源与东财出站的离线预检（issue #160）。

真实入口（HTTP ``POST /api/v1/deep-research/generate/stream`` →
``DeepResearchService.generate_report`` → ``run_dual_track`` →
``build_shared_context``）下保留真实 DataFetcherManager 选择/聚合、阶段 0
并发装配、运行绑定、日线窗口认领与报告落库/日缓存。供应商替身复用既有
分层用例的夹具（``_MultiSourceFetcher``/``_LegacyFetcher`` 与既有
``install_cps_dispatch``），同时注册**真实生产 ``EfinanceFetcher``**（仅
实时行情能力）：东财 push2 出站脚本化在真实 ``requests.Session.send``
终端——生产请求构造链（efinance SDK → ``Session.request``，含
``eastmoney_patch`` 预算/取消上下文）保持真实，替身只按请求 query 合成
clist 响应并对其他出站直接失败；iFinD 标准 HTTP 在同一 curl 传输边界按
请求窗口合成完整会话（完整同源窗口需要 ≥20 根 K 线，既有 3 会话合成
载荷覆盖不到）。

采纳与派发分开断言：最终来源、口径、截止日与字段来源读自落库报告与 run
上下文（生产事实）；东财 send 终端只记录净化后的 method/域名/路径、pn/pz、
生效代理模式、run/deadline 绑定与脚本化结果——连接级 wire 结论由既有分层
用例承接（实时排序、日线路由、板块出站代理），不在本场景冒称已观测；
取消在发送边界可控挂起下观测（出站次数/上下文绑定/落盘一致性硬断言，
晚到分页报价的已知违例以严格 xfail 见证，见本文件 LateEfinanceQuoteAdopted）。
冷跑后同标的同维度同日以新 run id 复请求：暖命中必须同一 report
id 且零新增派发；不可缓存的兜底场景不做暖命中断言。
"""

from __future__ import annotations

import json
import socket
import threading
import time
from collections import Counter
from datetime import date
from decimal import Decimal
from pathlib import Path
from threading import Event
from typing import Any, Dict, Iterator, Optional, Tuple
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
import requests
import uvicorn
from fastapi import FastAPI
from requests.utils import select_proxy

from data_provider.base import DataFetcherManager
from data_provider.realtime_types import CircuitBreaker
from tests.ifind_daily_testutil import LATEST_SESSION, http_enabled_config, strict_calendar
from tests.test_ifind_http_daily_adapter import (  # noqa: F401 — pytest fixture
    fresh_token_cache,
    json_dumps,
    synthetic_payload,
    token_payload,
)
from tests.test_ifind_http_daily_routing import (  # noqa: F401 — provider_runs: pytest fixture
    _LegacyFetcher,
    provider_runs,
)
from tests.test_realtime_eastmoney_last_order import (
    _MultiSourceFetcher,
    _make_quote,
)
from data_provider.realtime_types import RealtimeSource

STOCK_CODE = "600519"
STOCK_NAME = "贵州茅台"
TENCENT_PRICE = 1688.0
EASTMONEY_PRICE = 1700
CONCEPTS = ["沪股通", "融资融券", "白酒概念"]
# 环境代理 fixture URL（仅回环地址；send 终端被脚本化，代理永不被拨号）
AMBIENT_PROXY_URL = "http://127.0.0.1:8090"
# 东财 push2 clist 接口（真实 efinance SDK 的实时行情出站目标）
CLIST_HOST = "push2.eastmoney.com"
CLIST_PATH = "/api/qt/clist/get"


# ---------------------------------------------------------------------------
# 薄分发适配器：完整同源窗口场景在既有 curl 传输边界按请求窗口合成会话
# ---------------------------------------------------------------------------


def install_window_dispatch(
    monkeypatch: pytest.MonkeyPatch, calls: list[dict[str, Any]], *, short: bool = False,
) -> None:
    """既有 curl 传输边界的薄分发：token/概念批次与短窗载荷复用既有协议
    工厂；完整窗口批次按 body 的 startdate/enddate 经受控严格日历合成完整
    同源载荷（CPS=6 取数口径价格 ≈ 未复权 × 0.9，CPS=1 对照口径 VWAP 落在
    当日区间，量额两口径逐日相等）。``short=True`` 回放既有 3 会话合成载荷
    ——对 260 日需求构成「真实派发后整窗资格拒绝」的兜底前分支。"""
    from data_provider import ifind_http_daily_adapter as H
    from src.core.trading_calendar import trading_sessions_between

    counter = {"n": 0}

    def fake_curl_post(url: str, headers: Any, body: Any, *, label: str) -> Tuple[int, bytes]:
        try:
            request = json.loads(body or b"{}")
        except ValueError:
            request = {}
        cps = str((request.get("functionpara") or {}).get("CPS") or "")
        parsed = urlsplit(url)
        calls.append({
            "label": label, "host": parsed.hostname, "path": parsed.path,
            "cps": cps,
            "identity": str(request.get("codes") or ""),
            "window": f"{request.get('startdate')}~{request.get('enddate')}"
                      if request.get("startdate") else "",
        })
        if url == H._TOKEN_ENDPOINT:
            counter["n"] += 1
            return 200, json_dumps(token_payload(f"auto-token-{counter['n']}", int(time.time()) + 86400)).encode()
        identity = str(request.get("codes") or "")
        if label == "concepts":
            assert url == H._FINANCE_BASIC_ENDPOINT, url  # 硬性核对概念批次实际 endpoint
            payload = {"errorcode": 0, "errmsg": "success", "tables": [
                {"thscode": identity, "table": {"ths_the_concept_stock": [",".join(CONCEPTS)]}},
            ]}
            return 200, json_dumps(payload).encode()
        if label != "history":
            # 清单之外未分类派发显式失败：不假绿
            raise AssertionError(f"uncategorized curl dispatch: {label} {url}")
        assert url == H._HTTP_ENDPOINT, url  # 硬性核对日线批次实际 endpoint
        if short:
            return 200, json_dumps(synthetic_payload(identity=identity, prices="adjusted" if cps == "6" else "raw")).encode()
        sessions = trading_sessions_between(
            "cn", date.fromisoformat(request["startdate"]), date.fromisoformat(request["enddate"]),
        )
        return 200, json_dumps(_window_payload(identity, sessions, cps=cps)).encode()

    monkeypatch.setattr(H, "_http_api_curl_post", fake_curl_post)


def _window_payload(identity: str, sessions: list[date], *, cps: str) -> dict[str, Any]:
    adjusted = cps == "6"
    times: list[str] = []
    columns: dict[str, list[Decimal]] = {f: [] for f in ("open", "high", "low", "close", "volume", "amount")}
    for i, session in enumerate(sessions):
        base = Decimal(1700 + i * 2)
        raw = {"open": base, "high": base + 22, "low": base - 6, "close": base + 18}
        volume = Decimal(30000000 + i)
        amount = raw["close"] * volume  # 未复权 VWAP == close ∈ [low, high]
        times.append(session.isoformat())
        for field, value in raw.items():
            columns[field].append((value * Decimal("0.9") if adjusted else value).quantize(Decimal("0.1")))
        columns["volume"].append(volume)
        columns["amount"].append(amount)
    return {"errorcode": 0, "errmsg": "success", "tables": [
        {"thscode": identity, "time": times, "table": columns},
    ]}


def install_eastmoney_send_seam(
    monkeypatch: pytest.MonkeyPatch, sends: list[dict[str, Any]], *, ambient_proxy: Optional[str],
    mode: Optional[str] = None,
) -> Optional[Tuple[Event, Event, Event]]:
    """真实 ``requests.Session.send`` 终端替身缝（issue #160）。

    生产请求构造链保持真实（efinance SDK → ``Session.request``，含
    ``eastmoney_patch`` 的预算/取消上下文）；替身只对东财 push2 clist
    接口按请求 query 的 fields 合成单页响应，并在观测点（worker 上下文）
    记录净化后的 method/域名/路径、pn/pz、``select_proxy`` 读出的生效代理、
    板块专项代理绑定值、run/deadline 绑定与取消标记、脚本化结果（成功
    ``result`` 为状态码、传输故障为异常类名；``outcome`` 区分 ``ok`` 与
    ``unexpected``）。任何其他出站先落同形净化记录再失败，保证进程内零
    真实外部流量且「未观测到」不假绿。代理发现一律走本替身
    （``get_environ_proxies`` 无条件替换）：直连固定 ``{}``（不读环境
    变量，也不读 macOS 系统配置代理——``env -i`` 也挡不住它）；
    ``ambient_proxy`` 非空时返回回环 fixture URL 的显式映射，不读操作系统
    代理发现。

    ``mode`` 为失败/取消共用注入（返回 ``(entered, release, cancelled)``
    三个 gate，默认 ``None`` 返回 ``None``）：``"failure"`` 令每个 pz=200
    请求在真实终端抛 ``ConnectionError``（重试会留下逐条记录）；``"hold"``
    令每个 pz=200 请求挂起直到 ``release``（防死锁上限 10 秒后按
    ``Timeout`` 释放），用于在发送边界持住首个真实派发后注入取消。"""
    monkeypatch.setattr(
        requests.sessions, "get_environ_proxies",
        lambda url, no_proxy=None: (
            {"http": ambient_proxy, "https": ambient_proxy} if ambient_proxy is not None else {}
        ),
    )
    entered, release, cancelled = Event(), Event(), Event()

    def scripted_send(session: requests.Session, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        # PreparedRequest 在 worker 上下文被观测：板块专项代理的绑定值在
        # 同一观测点如实记录（主线程读取对 worker 上下文不构成证明）。
        from src.core.research_run import current_research

        from src.patches.eastmoney_patch import request_deadline, sector_eastmoney_proxy

        url = urlsplit(request.url)
        query = parse_qs(url.query)
        record = {
            "method": request.method, "host": url.hostname, "path": url.path,
            "pn": query["pn"][0] if "pn" in query else "",
            "pz": query["pz"][0] if "pz" in query else "",
            "proxy": select_proxy(request.url, kwargs.get("proxies") or {}),
            "sector_proxy": sector_eastmoney_proxy.get(),
            "after_cancel": cancelled.is_set(),
            "run_bound": current_research.get() is not None,
            "deadline_bound": request_deadline.get() is not None,
            "outcome": "ok", "result": None,
        }
        if url.hostname != CLIST_HOST or url.path != CLIST_PATH:
            # 意外出站先落一条净化记录（outcome 如实为 unexpected）再失败：
            # 运行时若吞掉 AssertionError，记录仍证明非预期派发发生过。
            record["outcome"] = "unexpected"
            sends.append(record)
            raise AssertionError(
                f"unexpected outbound dispatch: {request.method} {url.hostname}{url.path}"
            )
        if mode == "failure" and record["pz"] == "200":
            record["outcome"] = "failed"
            record["result"] = "ConnectionError"
            sends.append(record)
            raise requests.ConnectionError("fixture transport failure")
        if mode == "hold" and record["pz"] == "200":
            entered.set()
            if not release.wait(10):
                record["outcome"] = "failed"
                record["result"] = "Timeout"
                sends.append(record)
                raise requests.Timeout("fixture deadline")
        payload = dict.fromkeys(query["fields"][0].split(","), 1.0)
        payload.update(f12="600519", f14="贵州茅台", f2=EASTMONEY_PRICE,
                       f124=1793948403, f297=20261106)
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({"data": {"total": 1, "diff": [payload]}}).encode()
        record["result"] = response.status_code
        sends.append(record)
        return response

    monkeypatch.setattr(requests.Session, "send", scripted_send)
    if mode is None:
        return None
    return entered, release, cancelled


# ---------------------------------------------------------------------------
# 夹具：真实入口 + 真实 manager + 隔离的存储与无关聚合
# ---------------------------------------------------------------------------


class Preflight:
    def __init__(self, client: httpx.Client, adapters: Dict[str, Any],
                 curl_calls: list[dict[str, Any]], em_sends: list[dict[str, Any]],
                 scenario: str):
        self.client = client
        self.adapters = adapters
        self.curl_calls = curl_calls
        self.em_sends = em_sends
        self.scenario = scenario

    def generate(self, force_refresh: bool = False) -> Dict[str, Any]:
        run_id = uuid4().hex
        response = self.client.post("/generate/stream", json={
            "stock_code": STOCK_CODE, "stock_name": STOCK_NAME,
            "dims": ["data"], "force_refresh": force_refresh, "run_id": run_id,
        })
        assert response.status_code == 200, response.text
        events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
        terminals = [event for event in events if event["type"] in {"done", "error"}]
        assert len(terminals) == 1, [event["type"] for event in events]
        terminal = terminals[0]
        assert terminal.get("run_id") == run_id
        return terminal

    def wait_gate_released(self) -> None:
        from api.v1.endpoints import deep_research as endpoint

        deadline = time.monotonic() + 5
        while endpoint._IN_FLIGHT_REQUESTS:
            assert time.monotonic() < deadline
            time.sleep(0.01)


def _make_manager(monkeypatch: pytest.MonkeyPatch, fetchers: list[Any]) -> DataFetcherManager:
    """真实 DataFetcherManager（注入既有分层替身 fetcher），两条生产入口
    （``data_tools``/``history_loader`` 单例）接到同一实例。"""
    import src.agent.tools.data_tools as data_tools
    import src.services.history_loader as history_loader

    manager = DataFetcherManager(fetchers=fetchers)
    monkeypatch.setattr(data_tools, "_get_fetcher_manager", lambda: manager)
    monkeypatch.setattr(history_loader, "_get_fetcher_manager", lambda: manager)
    return manager


@pytest.fixture
def source_preflight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
                     fresh_token_cache: None) -> Iterator[Preflight]:
    from api.v1.endpoints import deep_research as endpoint
    from data_provider.akshare_fetcher import AkshareFetcher
    from data_provider.efinance_fetcher import EfinanceFetcher
    from src.config import Config
    from src.services import deep_research_service as service
    from src.storage import DatabaseManager

    scenario = request.param
    strict_calendar(monkeypatch)
    config = http_enabled_config(monkeypatch)
    # 隔离与 #160 无关的财务聚合/模型供应商；行情与日线链路保持真实。
    config.enable_fundamental_pipeline = False
    config.enable_realtime_quote = True
    config.fundamental_stage_timeout_seconds = 5.0
    config.deep_research_timeout_seconds = 120
    monkeypatch.setattr(Config, "is_agent_available", lambda self: True)
    # 防封禁随机休眠不在断言范围：关闭以保持用例时长确定性
    monkeypatch.setattr(AkshareFetcher, "random_sleep", lambda self, *a, **k: None)
    monkeypatch.setattr(EfinanceFetcher, "random_sleep", lambda self, *a, **k: None)
    # 熔断器健康与本票无关：每用例独立实例
    import data_provider.realtime_types as realtime_types

    monkeypatch.setattr(realtime_types, "_realtime_circuit_breaker",
                        CircuitBreaker(failure_threshold=3, cooldown_seconds=60, half_open_max_calls=1))
    monkeypatch.setattr(
        DataFetcherManager, "_daily_source_health",
        CircuitBreaker(failure_threshold=3, cooldown_seconds=60, half_open_max_calls=1),
    )
    for var in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(var, raising=False)

    curl_calls: list[dict[str, Any]] = []
    em_sends: list[dict[str, Any]] = []
    multi = _MultiSourceFetcher(
        {"tencent": _make_quote(RealtimeSource.TENCENT, provider_timestamp="2026-11-06T07:00:03+00:00")}
        if scenario == "primary"
        else {
            "tencent": RuntimeError("tencent unavailable"),
            "sina": RuntimeError("sina unavailable"),
        }
    )
    if scenario == "primary":
        # issue #169 复审：供应商量比在采纳边界按当日 session 准入投影。
        # 腾讯样本戳 2026-11-06T15:00:03+08（当日收盘完成、时间资格合格），
        # 仅把市场时钟钉到同一交易所日收盘后即可保住早停语义；价格 TTL
        # 时效时钟走真实 UTC now，stale-price 证据断言不受影响。
        from datetime import datetime as _frozen_dt
        from zoneinfo import ZoneInfo as _frozen_tz

        frozen_market_now = _frozen_dt(2026, 11, 6, 15, 5, tzinfo=_frozen_tz("Asia/Shanghai"))

        def _frozen_market_now(market, current_time=None):
            return current_time if current_time is not None else frozen_market_now

        monkeypatch.setattr(
            "src.core.trading_calendar.get_market_now", _frozen_market_now
        )
    # 真实生产 EfinanceFetcher（东财实时兜底）：出站在 requests.Session.send
    # 终端被脚本化；专属实时缓存清空、频控/UA 延迟关闭（防封禁休眠不在断言范围）
    import data_provider.efinance_fetcher as efinance_fetcher_module

    monkeypatch.setattr(efinance_fetcher_module, "_realtime_cache",
                        {"data": None, "timestamp": 0, "ttl": 600})
    monkeypatch.setattr(EfinanceFetcher, "_set_random_user_agent", lambda self: None)
    monkeypatch.setattr(EfinanceFetcher, "_enforce_rate_limit", lambda self: None)
    install_eastmoney_send_seam(
        monkeypatch, em_sends,
        ambient_proxy=AMBIENT_PROXY_URL if scenario == "fallback_ambient_proxy" else None,
    )
    efinance = EfinanceFetcher()
    install_window_dispatch(monkeypatch, curl_calls, short=(scenario != "primary"))
    legacy = _LegacyFetcher()
    # 逐日声明能力边界（manager 既有契约）：替身只承担实时或日线一侧
    multi.is_available_for_request = lambda capability="": capability == "realtime_quote"
    efinance.is_available_for_request = lambda capability="": capability == "realtime_quote"
    _make_manager(monkeypatch, [multi, efinance, legacy])

    # 服务/端点/存储隔离（monkeypatch 管理全局，teardown 还原，不清空共享态）
    monkeypatch.setattr(service, "_dual_track_adapter", None)
    monkeypatch.setattr(service, "_executor_instance", None)
    monkeypatch.setattr(service, "_DEEP_RESEARCH_DIR", tmp_path / "reports")
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    database = DatabaseManager(f"sqlite:///{tmp_path / 'reports.sqlite'}")
    monkeypatch.setattr(service, "get_db", lambda: database)
    monkeypatch.setattr(service, "_report_cache", {})
    monkeypatch.setattr(endpoint, "_RUNS", {})
    monkeypatch.setattr(endpoint, "_IN_FLIGHT_REQUESTS", {})

    app = FastAPI()
    app.include_router(endpoint.router)
    # 真 uvicorn + 独立 httpx 连接（既有 lifecycle fixture 模式）：取消场景需要
    # 在 SSE 生成进行中从另一连接发起 cancel——TestClient 的共享 portal 事件
    # 循环不支持该并发，同步 httpx 客户端天然隔离。
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=120,
                          trust_env=False) as client:
            yield Preflight(client, {"multi": multi, "legacy": legacy}, curl_calls,
                            em_sends, scenario)
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        listener.close()
        database._engine.dispose()


def _data_curl_calls(preflight: Preflight) -> list[dict[str, Any]]:
    """历史批次派发记录（label=history；token 换取与概念批次的 label 不同）。"""
    return [call for call in preflight.curl_calls if call.get("label") == "history"]


def _token_curl_calls(preflight: Preflight) -> list[dict[str, Any]]:
    return [call for call in preflight.curl_calls if call.get("label") == "token refresh"]


# ---------------------------------------------------------------------------
# 参数化报告场景：优选来源 / 有界兜底（直连与环境代理）；冷跑 + 同日暖命中
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("source_preflight", ["primary", "fallback", "fallback_ambient_proxy"], indirect=True)
def test_deep_research_report_records_adopted_source_and_dispatch_evidence(
    source_preflight: Preflight, provider_runs: list[dict[str, Any]],
) -> None:
    preflight = source_preflight
    terminal = preflight.generate()

    from api.v1.endpoints import deep_research as endpoint

    assert terminal["type"] == "done", terminal
    report_id = terminal["report_id"]
    assert report_id
    data_dim = (terminal.get("dimensions") or {}).get("data") or {}
    run_record = endpoint._RUNS.get(terminal["run_id"])
    assert run_record is not None
    ctx = run_record.control.context
    assert ctx is not None
    quote, history = ctx.quote, ctx.history

    if preflight.scenario == "primary":
        assert terminal["status"] == "success", terminal.get("error")
        # 非东财（腾讯）优先且字段齐全（东财零派发在下方派发边界统一断言）
        assert preflight.adapters["multi"].calls == ["tencent"]
        assert quote["price"] == TENCENT_PRICE
        assert quote["field_meta"]["current_price"]["source"] == "tencent"
        assert quote["field_meta"]["current_price"]["observed_at"] == "2026-11-06T07:00:03+00:00"
        # 时效/单位/资格（固定样本时点相对真实时钟必然远超 TTL → 确定性
        # stale，无需冻结时钟）：显示价被采纳，但规则资格如实拒绝——
        # is_stale=True、拒作规则证据（input_reasons=["stale"]）、单位已知、
        # 币种未知如实未知（样本未声明 currency）
        price_record = quote["field_meta"]["current_price"]
        assert price_record["is_stale"] is True
        assert price_record["rule_eligible"] is False
        assert price_record["input_reasons"] == ["stale"]
        assert price_record["unit"] == "currency_base"
        assert price_record["currency"] is None
        # 概念批次经同一 iFinD 传输边界取得并进入数据维度
        assert ctx.concept_membership["concepts"][0]["name"] == CONCEPTS[0]
        assert (data_dim.get("concept_membership") or {}).get("concepts")
        # 完整同源 iFinD 窗口被采纳：来源、口径与截止日进落库维度载荷
        assert data_dim["daily_history_source"] == "IfindHttpDailyFetcher"
        assert data_dim["daily_price_mode"] == "前复权(现金分红)"
        assert data_dim["daily_history_as_of"] == LATEST_SESSION.isoformat()
        assert len(history) >= 20 and history[-1]["date"] == LATEST_SESSION.isoformat()
        assert preflight.adapters["legacy"].calls == []
    else:
        # 有界兜底：腾讯与新浪均不可用 → 真实生产 EfinanceFetcher 经真实
        # efinance SDK→requests 链路出站并被采纳（source/价格读自采纳事实）；
        # iFinD 3 会话短窗真实派发后被整窗资格拒绝 → 既有候选链兜底被采纳
        # （非 iFinD 口径如实为空；连接级 wire 结论由既有出站用例承接）
        # 第三项 "em" 是 manager 采纳东财后的既有有界字段补充探测：efinance
        # SDK 固定字段集不含 PB/振幅，stub 内存应答 None，零额外供应商出站
        assert preflight.adapters["multi"].calls == ["tencent", "sina", "em"]
        assert quote["price"] == EASTMONEY_PRICE  # 唯一成功源（东财）提供
        assert quote["field_meta"]["current_price"]["source"] == "efinance"
        # SDK 响应携带 f124/f297 供应商时点，但 DSA Efinance 适配器不透传：
        # observed_at 如实未知，fetched_at 是本地记录的抓取时间，
        # 不伪称供应商时点被采纳
        assert quote["field_meta"]["current_price"]["observed_at"] is None
        assert quote["field_meta"]["current_price"]["fetched_at"]
        # 未知时效/资格与已知单位币种（实测代码事实）：observed_at 未知 →
        # is_stale 如实未知；适配器声明币种 CNY；资格投影在时效未知时
        # 不做时效拒绝（input_reasons 空 → rule_eligible=True——时效未知
        # 不构成拒作规则证据，与腾讯 stale 样本的明确拒绝相对照）
        assert quote["field_meta"]["current_price"]["is_stale"] is None
        assert quote["field_meta"]["current_price"]["unit"] == "currency_base"
        assert quote["field_meta"]["current_price"]["currency"] == "CNY"
        assert quote["field_meta"]["current_price"]["input_reasons"] == []
        assert quote["field_meta"]["current_price"]["rule_eligible"] is True
        assert preflight.adapters["legacy"].calls, "兜底候选必须真实派发"
        assert data_dim["daily_history_source"] == "LegacyOneFetcher"
        assert data_dim["daily_history_as_of"] is not None
        assert not data_dim["daily_price_mode"]
        # iFinD 短窗：真实派发后未采纳（资格拒绝）——报告如实降级为部分报告
        assert terminal["status"] == "partial"
        # 生产结构化诊断边界（record_provider_run）：iFinD 历史尝试因缺少
        # 交易日整窗拒绝，失败记录指向实际兜底源
        ifind_failures = [
            run for run in provider_runs
            if run.get("data_type") == "daily_data"
            and run.get("provider") == "IfindHttpDailyFetcher"
            and not run.get("success")
        ]
        assert len(ifind_failures) == 1, ifind_failures
        failure = ifind_failures[0]
        assert "完整窗口缺少交易日" in failure.get("error_message", "")
        assert "整窗不采纳" in failure.get("error_message", "")
        assert failure.get("fallback_to") == "LegacyOneFetcher"

    # 东财实时派发边界（真实 send 终端，净化记录）：fallback 恰两次成功出站，
    # 均为 GET push2 clist 且 pn=1——首页 pz=200（主流程，绑定 run/deadline）
    # + 分页线程 pz=1（SDK 自带分页线程池不继承外层上下文，既有分页行为非
    # 重试）；生效代理经 select_proxy 从请求 proxies 读出：直连变体无代理，
    # ambient 变体为回环 fixture URL（环境代理）；板块专项代理绑定值读自
    # 每次真实派发的观测点（worker 上下文），非主线程事后读取
    expected_proxy = AMBIENT_PROXY_URL if preflight.scenario == "fallback_ambient_proxy" else None
    if preflight.scenario == "primary":
        assert preflight.em_sends == []  # 东财零派发：唯一成功源已就绪，无兜底出站
    else:
        assert len(preflight.em_sends) == 2, preflight.em_sends
        assert all(call["method"] == "GET" for call in preflight.em_sends)
        assert all(call["host"] == CLIST_HOST and call["path"] == CLIST_PATH
                   for call in preflight.em_sends)
        assert [call["pn"] for call in preflight.em_sends] == ["1", "1"]
        assert [call["pz"] for call in preflight.em_sends] == ["200", "1"]
        assert [call["proxy"] for call in preflight.em_sends] == [expected_proxy, expected_proxy]
        assert all(call["sector_proxy"] is None for call in preflight.em_sends)
        assert all(call["outcome"] == "ok" and call["result"] == 200
                   for call in preflight.em_sends)
        assert all(call["after_cancel"] is False for call in preflight.em_sends)
        assert [call["run_bound"] for call in preflight.em_sends] == [True, False]
        assert [call["deadline_bound"] for call in preflight.em_sends] == [True, False]

    # 派发边界：一次换取 + CPS=6 取数 + CPS=1 单位对照，同身份同窗口
    assert len(_token_curl_calls(preflight)) == 1
    data_calls = _data_curl_calls(preflight)
    assert [call["cps"] for call in data_calls] == ["6", "1"]
    assert all(call["identity"] == "600519.SH" for call in data_calls)
    windows = {call["window"] for call in data_calls}
    assert len(windows) == 1 and "" not in windows, windows  # 同一实际请求窗口

    # iFinD 传输边界完整清单（无序计数，读自当前 adapter endpoint）：token×1、
    # concepts×1、history×2——过滤视图会漏掉 optional stages 捕获的意外 curl，
    # 完整清单让任何其它派发都使本测试失败，三类批次外的出站不得静默归类
    def _endpoint(url: str) -> Tuple[str, str]:
        parsed = urlsplit(url)
        return parsed.hostname or "", parsed.path

    from data_provider import ifind_http_daily_adapter as _ifind_http

    dispatch = Counter(
        (call["label"], call["host"], call["path"]) for call in preflight.curl_calls
    )
    assert dispatch == Counter({
        ("token refresh", *_endpoint(_ifind_http._TOKEN_ENDPOINT)): 1,
        ("concepts", *_endpoint(_ifind_http._FINANCE_BASIC_ENDPOINT)): 1,
        ("history", *_endpoint(_ifind_http._HTTP_ENDPOINT)): 2,
    }), preflight.curl_calls

    # 报告落库可读，且 /reports/{id}/dims 持久化维度与终态一致
    assert preflight.client.get(f"/reports/{report_id}").status_code == 200
    persisted = preflight.client.get(f"/reports/{report_id}/dims")
    assert persisted.status_code == 200, persisted.text
    persisted_dim = (persisted.json()["data"].get("dimensions") or {}).get("data") or {}
    for field in ("daily_history_source", "daily_price_mode", "daily_history_as_of"):
        assert persisted_dim[field] == data_dim[field]

    # ── 暖命中：同标的同维度同日、新 run id —— 零新增派发（仅可缓存场景）──
    if terminal["status"] != "success":
        return
    preflight.wait_gate_released()
    calls_before = list(preflight.curl_calls)
    sends_before = list(preflight.em_sends)
    adapters_before = {name: list(adapter.calls) for name, adapter in preflight.adapters.items()}
    warm = preflight.generate()
    assert warm["type"] == "done" and warm["status"] == "success"
    assert warm.get("cache_hit") is True
    assert warm["report_id"] == report_id
    assert warm["dimensions"] == terminal["dimensions"]
    assert preflight.curl_calls == calls_before
    assert preflight.em_sends == sends_before
    for name, adapter in preflight.adapters.items():
        assert adapter.calls == adapters_before[name]


# ---------------------------------------------------------------------------
# 发送边界失败与取消（同一 seam 注入，共用 fallback fixture；issue #160）
# ---------------------------------------------------------------------------


class LateEfinanceQuoteAdopted(AssertionError):
    """已知基线缺口（留给 #92 独立处理）：取消后 SDK 分页线程（不继承外层
    run/deadline 上下文）的晚到报价被采纳进已取消报告的 retained_facts。"""


@pytest.mark.parametrize("source_preflight", ["fallback"], indirect=True)
def test_send_failure_at_transport_boundary_records_single_dispatch(
    source_preflight: Preflight, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """首个 push2 出站在真实 send 终端传输失败：恰一次派发、零重试（重试会
    留下第二条记录）；实时行情如实缺失并降级部分报告，Legacy 日线兜底继续。"""
    gate = install_eastmoney_send_seam(
        monkeypatch, source_preflight.em_sends, ambient_proxy=None, mode="failure")
    assert gate is not None
    terminal = source_preflight.generate()
    from api.v1.endpoints import deep_research as endpoint

    failed = source_preflight.em_sends  # 每笔派发都如实留痕（含失败）
    assert len(failed) == 1, failed
    assert failed[0]["host"] == CLIST_HOST and failed[0]["pz"] == "200"
    assert failed[0]["result"] == "ConnectionError" and failed[0]["outcome"] == "failed"
    assert failed[0]["after_cancel"] is False
    assert failed[0]["run_bound"] and failed[0]["deadline_bound"]
    assert terminal["type"] == "done" and terminal["status"] == "partial"
    assert terminal["report_id"]
    ctx = endpoint._RUNS[terminal["run_id"]].control.context
    assert ctx.quote == {}
    assert "实时行情缺失" in ctx.limitations
    data_dim = (terminal.get("dimensions") or {}).get("data") or {}
    assert data_dim["daily_history_source"] == "LegacyOneFetcher"
    persisted = source_preflight.client.get(f"/reports/{terminal['report_id']}/dims")
    assert persisted.status_code == 200
    assert ((persisted.json()["data"].get("dimensions") or {}).get("data") or {})[
        "daily_history_source"] == "LegacyOneFetcher"


@pytest.mark.parametrize("source_preflight", ["fallback"], indirect=True)
@pytest.mark.xfail(strict=True, raises=LateEfinanceQuoteAdopted,
                   reason="baseline integrates late paginated quote after phase-zero "
                          "cancellation (#92); rerun with --runxfail to treat as a live check")
def test_cancel_during_held_transport_keeps_report_honest(
    source_preflight: Preflight, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取消反例（发送边界可控挂起 + 阶段 0 兄弟顺序重建）：取消响应与互斥、
    终态身份、落盘一致性、出站次数与上下文绑定全部硬断言；仅「晚到报价被
    采纳进已取消报告」这一已知违例经严格 xfail 见证（异常类型严格限定，
    意外失败不被 xfail 吞；生产修复后本用例严格 XPASS）。

    持住首个 push2 真实派发的同时，延迟基本面（quote 的兄弟）返回时机直至
    真实阶段 0 quote Future 完成——确定性重建「取消到达时装配器正忙于兄弟」
    的可达调度顺序（SDK 自带分页线程池不继承外层上下文，晚到页请求不绑定
    run/deadline，与 docs 实测说明一致）。"""
    from concurrent.futures import ThreadPoolExecutor

    from src.deep_research_dims import context as context_mod

    quote_finished = Event()
    original_submit = ThreadPoolExecutor.submit
    original_fundamental = context_mod._safe_fundamental

    def tracked_submit(pool: ThreadPoolExecutor, fn: Any, *args: Any, **kwargs: Any) -> Any:
        future = original_submit(pool, fn, *args, **kwargs)
        if args and args[0] is context_mod._safe_quote:
            future.add_done_callback(lambda _: quote_finished.set())
        return future

    def slower_fundamental(*args: Any, **kwargs: Any) -> Any:
        result = original_fundamental(*args, **kwargs)
        if not quote_finished.wait(8):
            raise RuntimeError("probe failed to reach completion gate")
        return result

    monkeypatch.setattr(ThreadPoolExecutor, "submit", tracked_submit)
    monkeypatch.setattr(context_mod, "_safe_fundamental", slower_fundamental)
    gate = install_eastmoney_send_seam(
        monkeypatch, source_preflight.em_sends, ambient_proxy=None, mode="hold")
    assert gate is not None
    entered, release, cancelled = gate
    client = source_preflight.client
    run_id = uuid4().hex
    with ThreadPoolExecutor(max_workers=1) as pool:
        generating = pool.submit(client.post, "/generate/stream", json={
            "stock_code": STOCK_CODE, "stock_name": STOCK_NAME,
            "dims": ["data"], "run_id": run_id,
        })
        try:
            assert entered.wait(8), "fixture 未能到达首个 push2 派发"
            assert client.post(f"/runs/{run_id}/cancel").json()["status"] == "cancelling"
            cancelled.set()
            # 取消中的 run 保持同标的生成互斥（既有生命周期契约）
            assert client.post("/generate/stream", json={
                "stock_code": STOCK_CODE, "stock_name": STOCK_NAME,
                "dims": ["data"], "run_id": uuid4().hex,
            }).status_code == 409
        finally:
            release.set()
        response = generating.result(timeout=12)
    terminals = [
        json.loads(line[6:]) for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    terminals = [event for event in terminals if event["type"] in ("done", "error")]
    assert len(terminals) == 1
    terminal = terminals[0]
    assert terminal["type"] == "done" and terminal["status"] == "partial"
    assert terminal["end_reason"] == "cancelled"
    rid = terminal["report_id"]
    assert rid
    # 报告落盘与 SSE 终态同一版本：/reports/{rid}/dims 读回与终态逐字段一致
    history = client.get(f"/reports/{rid}/dims")
    assert history.status_code == 200
    stored = history.json()["data"]["dimensions"]["data"]
    assert stored == terminal["dimensions"]["data"]
    # run 生命周期收尾（既有 lifecycle 收尾方式）：gate 释放后 run 终态 finished
    source_preflight.wait_gate_released()
    assert client.get(f"/runs/{run_id}").json()["status"] == "finished"
    # 出站边界（先无条件核对，再允许定向已知违例成为严格 xfail）：总数最多
    # 两笔——取消前主流程恰一次 pz=200（run/deadline 绑定、取消标记未置位），
    # 其后只可能来自 SDK 不继承外层上下文的分页线程（pz=1、取消后、不绑定）
    assert source_preflight.em_sends, "取消前必须已有一次真实派发"
    assert len(source_preflight.em_sends) <= 2, source_preflight.em_sends
    first = source_preflight.em_sends[0]
    assert first["host"] == CLIST_HOST and first["pz"] == "200"
    assert first["result"] == 200 and first["outcome"] == "ok"
    assert first["after_cancel"] is False
    assert first["run_bound"] and first["deadline_bound"]
    # 晚到每笔逐项核对 host/path/状态与绑定（主流程违规续发 pz=200 同样在此暴露）
    for call in source_preflight.em_sends[1:]:
        assert call["host"] == CLIST_HOST and call["path"] == CLIST_PATH
        assert call["pz"] == "1" and call["after_cancel"] is True
        assert call["run_bound"] is False and call["deadline_bound"] is False
        assert call["outcome"] == "ok" and call["result"] == 200
    # 定向已知失败见证（其余链路已全部硬断言）：晚到分页报价被采纳进已取消
    # 报告 → 记录基线缺口并触发严格 xfail；不采纳（修复后）则本用例直接通过
    late_fact = [fact for fact in stored["retained_facts"]
                 if fact["tool"] == "get_realtime_quote" and fact["label"] == "价格"]
    if late_fact:
        assert len(source_preflight.em_sends) == 2, source_preflight.em_sends
        assert len(late_fact) == 1
        assert late_fact[0]["source"] == "efinance"
        assert float(late_fact[0]["value"]) == EASTMONEY_PRICE
        raise LateEfinanceQuoteAdopted("late registered price persisted in cancelled report")
