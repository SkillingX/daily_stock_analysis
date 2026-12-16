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
上下文（生产事实）；东财 send 终端只记录净化后的 method/域名/路径、pn、
生效代理模式与脚本化结果——连接级 wire 结论由既有分层用例承接（实时
排序、日线路由、板块出站代理、真实取消生命周期），不在本场景冒称已
观测。冷跑后同标的同维度同日以新 run id 复请求：暖命中必须同一 report
id 且零新增派发；不可缓存的兜底场景不做暖命中断言。
"""

from __future__ import annotations

import json
import time
from datetime import date
from decimal import Decimal
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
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
    monkeypatch: pytest.MonkeyPatch, calls: List[dict], *, short: bool = False,
) -> None:
    """既有 curl 传输边界的薄分发：token/概念批次与短窗载荷复用既有协议
    工厂；完整窗口批次按 body 的 startdate/enddate 经受控严格日历合成完整
    同源载荷（CPS=6 取数口径价格 ≈ 未复权 × 0.9，CPS=1 对照口径 VWAP 落在
    当日区间，量额两口径逐日相等）。``short=True`` 回放既有 3 会话合成载荷
    ——对 260 日需求构成「真实派发后整窗资格拒绝」的兜底前分支。"""
    from data_provider import ifind_http_daily_adapter as H
    from src.core.trading_calendar import trading_sessions_between

    counter = {"n": 0}

    def fake_curl_post(url, headers, body, *, label):
        try:
            request = json.loads(body or b"{}")
        except ValueError:
            request = {}
        cps = str((request.get("functionpara") or {}).get("CPS") or "")
        calls.append({
            "label": label, "cps": cps,
            "identity": str(request.get("codes") or ""),
            "window": f"{request.get('startdate')}~{request.get('enddate')}"
                      if request.get("startdate") else "",
        })
        if url == H._TOKEN_ENDPOINT:
            counter["n"] += 1
            return 200, json_dumps(token_payload(f"auto-token-{counter['n']}", int(time.time()) + 86400)).encode()
        identity = str(request.get("codes") or "")
        if label == "concepts":
            payload = {"errorcode": 0, "errmsg": "success", "tables": [
                {"thscode": identity, "table": {"ths_the_concept_stock": [",".join(CONCEPTS)]}},
            ]}
            return 200, json_dumps(payload).encode()
        if short:
            return 200, json_dumps(synthetic_payload(identity=identity, prices="adjusted" if cps == "6" else "raw")).encode()
        sessions = trading_sessions_between(
            "cn", date.fromisoformat(request["startdate"]), date.fromisoformat(request["enddate"]),
        )
        return 200, json_dumps(_window_payload(identity, sessions, cps=cps)).encode()

    monkeypatch.setattr(H, "_http_api_curl_post", fake_curl_post)


def _window_payload(identity: str, sessions: List[date], *, cps: str) -> dict:
    adjusted = cps == "6"
    times: List[str] = []
    columns: Dict[str, List[Decimal]] = {f: [] for f in ("open", "high", "low", "close", "volume", "amount")}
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
    monkeypatch: pytest.MonkeyPatch, sends: List[dict], *, ambient_proxy: Optional[str],
) -> None:
    """真实 ``requests.Session.send`` 终端替身缝（issue #160）。

    生产请求构造链保持真实（efinance SDK → ``Session.request``，含
    ``eastmoney_patch`` 的预算/取消上下文）；替身只对东财 push2 clist
    接口按请求 query 的 fields 合成单页响应，并在观测点（worker 上下文）
    记录净化后的 method/域名/路径、pn、``select_proxy`` 读出的生效代理、
    板块专项代理绑定值与脚本化结果。任何其他出站先落同形净化记录再失败，
    保证进程内零真实外部流量且「未观测到」不假绿。代理发现一律走本
    替身（``get_environ_proxies`` 无条件替换）：直连固定 ``{}``（不读环境
    变量，也不读 macOS 系统配置代理——``env -i`` 也挡不住它）；``ambient_proxy``
    非空时返回回环 fixture URL 的显式映射，不读操作系统代理发现。"""
    monkeypatch.setattr(
        requests.sessions, "get_environ_proxies",
        lambda url, no_proxy=None: (
            {"http": ambient_proxy, "https": ambient_proxy} if ambient_proxy is not None else {}
        ),
    )

    def scripted_send(session, request, **kwargs):
        # PreparedRequest 在 worker 上下文被观测：板块专项代理的绑定值在
        # 同一观测点如实记录（主线程读取对 worker 上下文不构成证明）。
        from src.patches.eastmoney_patch import sector_eastmoney_proxy

        url = urlsplit(request.url)
        record = {
            "method": request.method, "host": url.hostname, "path": url.path,
            "pn": "", "proxy": select_proxy(request.url, kwargs.get("proxies") or {}),
            "sector_proxy": sector_eastmoney_proxy.get(), "outcome": "ok",
        }
        if url.hostname != CLIST_HOST or url.path != CLIST_PATH:
            # 意外出站先落一条净化记录再失败：运行时若吞掉 AssertionError，
            # 「零非预期出站/板块代理未绑定」不得凭空缺记录而假绿。
            sends.append(record)
            raise AssertionError(
                f"unexpected outbound dispatch: {request.method} {url.hostname}{url.path}"
            )
        query = parse_qs(url.query)
        payload = dict.fromkeys(query["fields"][0].split(","), 1.0)
        payload.update(f12="600519", f14="贵州茅台", f2=EASTMONEY_PRICE,
                       f124=1793948403, f297=20261106)
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({"data": {"total": 1, "diff": [payload]}}).encode()
        record["pn"] = query["pn"][0]
        sends.append(record)
        return response

    monkeypatch.setattr(requests.Session, "send", scripted_send)


# ---------------------------------------------------------------------------
# 夹具：真实入口 + 真实 manager + 隔离的存储与无关聚合
# ---------------------------------------------------------------------------


class Preflight:
    def __init__(self, client: TestClient, adapters: Dict[str, Any], curl_calls: List[dict],
                 em_sends: List[dict], scenario: str):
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


def _make_manager(monkeypatch: pytest.MonkeyPatch, fetchers: List[Any]) -> DataFetcherManager:
    """真实 DataFetcherManager（注入既有分层替身 fetcher），两条生产入口
    （``data_tools``/``history_loader`` 单例）接到同一实例。"""
    import src.agent.tools.data_tools as data_tools
    import src.services.history_loader as history_loader

    manager = DataFetcherManager(fetchers=fetchers)
    monkeypatch.setattr(data_tools, "_get_fetcher_manager", lambda: manager)
    monkeypatch.setattr(history_loader, "_get_fetcher_manager", lambda: manager)
    return manager


@pytest.fixture
def source_preflight(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
                     fresh_token_cache) -> Iterator[Preflight]:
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

    curl_calls: List[dict] = []
    em_sends: List[dict] = []
    multi = _MultiSourceFetcher(
        {"tencent": _make_quote(RealtimeSource.TENCENT, provider_timestamp="2026-11-06T07:00:03+00:00")}
        if scenario == "primary"
        else {
            "tencent": RuntimeError("tencent unavailable"),
            "sina": RuntimeError("sina unavailable"),
        }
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
    with TestClient(app) as client:
        yield Preflight(client, {"multi": multi, "legacy": legacy}, curl_calls, em_sends, scenario)


def _data_curl_calls(preflight: Preflight) -> List[dict]:
    """历史批次派发记录（label=history；token 换取与概念批次的 label 不同）。"""
    return [call for call in preflight.curl_calls if call.get("label") == "history"]


def _token_curl_calls(preflight: Preflight) -> List[dict]:
    return [call for call in preflight.curl_calls if call.get("label") == "token refresh"]


# ---------------------------------------------------------------------------
# 参数化报告场景：优选来源 / 有界兜底（直连与环境代理）；冷跑 + 同日暖命中
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("source_preflight", ["primary", "fallback", "fallback_ambient_proxy"], indirect=True)
def test_deep_research_report_records_adopted_source_and_dispatch_evidence(
    source_preflight: Preflight, provider_runs: List[dict],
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
        # 非东财（腾讯）优先且字段齐全：已注册的真实东财 fetcher 零派发
        assert preflight.adapters["multi"].calls == ["tencent"]
        assert preflight.em_sends == []
        assert quote["price"] == TENCENT_PRICE
        assert quote["field_meta"]["current_price"]["source"] == "tencent"
        assert quote["field_meta"]["current_price"]["observed_at"] == "2026-11-06T07:00:03+00:00"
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

    # 东财实时派发边界（真实 send 终端，净化记录）：恰两次成功出站，均为
    # GET push2 clist 且 pn=1——SDK 分页探测 + 首页（既有分页行为，非重试）；
    # 生效代理经 select_proxy 从请求 proxies 读出：直连变体无代理，
    # ambient 变体为回环 fixture URL（环境代理）；板块专项代理绑定值读自
    # 每次真实派发的观测点（worker 上下文），非主线程事后读取
    if preflight.scenario == "primary":
        assert preflight.em_sends == []  # 东财零派发
    else:
        expected_proxy = AMBIENT_PROXY_URL if preflight.scenario == "fallback_ambient_proxy" else None
        assert len(preflight.em_sends) == 2, preflight.em_sends
        assert all(call["method"] == "GET" for call in preflight.em_sends)
        assert all(call["host"] == CLIST_HOST and call["path"] == CLIST_PATH
                   for call in preflight.em_sends)
        assert [call["pn"] for call in preflight.em_sends] == ["1", "1"]
        assert [call["proxy"] for call in preflight.em_sends] == [expected_proxy, expected_proxy]
        assert all(call["sector_proxy"] is None for call in preflight.em_sends)
        assert all(call["outcome"] == "ok" for call in preflight.em_sends)

    # 派发边界：一次换取 + CPS=6 取数 + CPS=1 单位对照，同身份同窗口
    assert len(_token_curl_calls(preflight)) == 1
    data_calls = _data_curl_calls(preflight)
    assert [call["cps"] for call in data_calls] == ["6", "1"]
    assert all(call["identity"] == "600519.SH" for call in data_calls)
    windows = {call["window"] for call in data_calls}
    assert len(windows) == 1 and "" not in windows, windows  # 同一实际请求窗口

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
