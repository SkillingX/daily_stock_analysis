"""Offline Web transport and shared SQLite admission. Never use developer credentials."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
import multiprocessing
import threading
import time

import httpx
import pytest
from mcp.types import CallToolResult

from src.config import Config
from src.core.research_run import ResearchRun, ResearchStopped
from src.patches.eastmoney_patch import request_deadline
from src.search_service import VolcSearchProvider, get_search_service, reset_search_service
from src.services import mcp_client
from src.storage import DatabaseManager, WebSearchReservation, get_db

ROW = dict(Title="贵州茅台 600519 分红公告", Url="https://www.stcn.com/article/123.html",
           Summary="贵州茅台 600519 现金分红", PublishTime=date.today().isoformat())


@pytest.fixture
def wire(monkeypatch, tmp_path):
    reset_search_service()
    DatabaseManager.reset_instance()
    env = tmp_path / ".env"
    env.touch()
    for key, value in dict(ENV_FILE=str(env), DATABASE_PATH=str(tmp_path / "budget.db"),
                           CODING_PLAN_SEARCH_PROVIDER="volc", VOLC_SEARCH_API_KEY="primary-fixture",
                           VOLC_SEARCH_DAILY_LIMIT="20", ZHIPU_FALLBACK_DAILY_LIMIT="2",
                           LLM_ZHIPU_API_KEY="standby-fixture", MINIMAX_API_KEYS="leftover").items():
        monkeypatch.setenv(key, value)
    config = Config._load_from_env()
    monkeypatch.setattr(Config, "_instance", config)
    calls = []

    async def post(self, request):
        calls.append(json.loads(request.content))
        assert request.headers["Authorization"] == "Bearer primary-fixture"
        return httpx.Response(200, json={"Result": {"WebResults": [ROW]}})

    async def mcp(endpoint, authorization, tool, arguments, **kw):
        assert authorization == "Bearer standby-fixture"
        calls.append(tool)
        return CallToolResult.model_validate(
            {"content": [{"type": "text", "text": "[]"}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", post)
    monkeypatch.setattr(mcp_client, "call_mcp_tool", mcp)
    yield config, calls
    reset_search_service()
    DatabaseManager.reset_instance()


def ledger():
    with get_db().get_session() as session:
        return [(row.provider, row.outcome) for row in session.query(WebSearchReservation).order_by(WebSearchReservation.id)]


@pytest.mark.parametrize("status,hint,expected", [
    (403, "", "authentication_failed"), (429, "quota exceeded", "quota_exhausted"),
    (429, "unknown", "business_error"), (400, "", "business_error"),
    (429, "RateLimitExceeded", "rate_limited"), (503, "", "http_503"), (0, "", "timeout"),
])
def test_transient_only(wire, monkeypatch, status, hint, expected):
    config, calls = wire

    async def post(*args, **kwargs):
        calls.append("volc")
        if not status:
            raise httpx.ReadTimeout("offline")
        return httpx.Response(status, text=hint)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", post)
    service = get_search_service()
    response = service.search_stock_events("600519", "贵州茅台")
    fallback = expected in {"timeout", "rate_limited", "http_503"}
    assert response.success == fallback
    assert calls == (["volc", "web_search_prime"] if fallback else ["volc"])
    assert ledger() == [("Volc", expected)] + ([("Zhipu", "success")] if fallback else [])
    assert [a["provider"] for a in response.attempts] == [p for p, _ in ledger()]
    config.zhipu_fallback_daily_limit = 0
    assert not get_search_service().search_stock_events("600519", "贵州茅台").success
    assert calls[-1] == "volc"


def test_authorization_cache_and_rollback(wire):
    config, calls = wire
    service = get_search_service()
    for _ in range(2):
        result = service.search_stock_news("600519", "贵州茅台")
        assert result.results and result.provider == "Volc"
    assert len(calls) == 1 and len(ledger()) == 1
    config.volc_search_api_key = ""
    assert not get_search_service().is_available and not service.search_stock_news("600519", "贵州茅台").success
    config.volc_search_api_key = "primary-fixture"
    config.zhipu_api_key = None
    assert get_search_service().search_stock_news("600519", "贵州茅台").results
    assert len(calls) == 2
    config.coding_plan_search_provider = "minimax"
    assert [p.name for p in get_search_service()._providers] == ["MiniMax"]
    config.minimax_api_keys = []
    assert not get_search_service().is_available


@pytest.mark.parametrize("rows", [[], [{"Title": None}], [ROW, {}], [dict(ROW, PublishTime=None)]])
def test_empty_filtered_or_partial_never_falls_back(wire, monkeypatch, rows):
    async def post(*args):
        return httpx.Response(200, json={"Result": {"WebResults": rows}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", post)
    result = get_search_service().search_stock_news("600519", "贵州茅台")
    assert bool(result.results) == (len(rows) == 2)
    assert len(ledger()) == 1
    if len(rows) == 2:
        assert result.malformed_rows == 1


def test_deadlines_cancellation_and_private_text(wire):
    provider = get_search_service()._providers[0]
    token = request_deadline.set(time.monotonic() - 1)
    try:
        assert not provider.search("贵州茅台").success
    finally:
        request_deadline.reset(token)
    run = ResearchRun(10)
    with run.bind():
        run.stop("cancelled")
        with pytest.raises(ResearchStopped):
            provider.search("贵州茅台")
    assert not provider.search("内部持仓 token=private").success
    assert not ledger() and not wire[1]


def test_concurrent_cache_and_revocation(wire, monkeypatch):
    config, calls = wire
    start, done = threading.Event(), threading.Event()
    original = httpx.AsyncHTTPTransport.handle_async_request

    async def late(*args, **kwargs):
        start.set()
        assert done.wait(5)
        return await original(*args, **kwargs)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", late)
    service = get_search_service()
    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(service.search_stock_news, "600519", "贵州茅台") for _ in range(2)]
        assert start.wait(5)
        config.volc_search_daily_limit = 0
        assert not get_search_service().is_available
        done.set()
        assert not any(job.result().results for job in jobs)
    assert len(calls) == 1 and not service._cache


def _claim(db, event, queue, query):
    DatabaseManager.reset_instance()
    Config._instance = Config(database_path=db)
    event.wait(20)
    queue.put(VolcSearchProvider._reserve("Volc", 1, query))


def test_two_processes_last_slot_and_crash(wire):
    assert not ledger()
    ctx = multiprocessing.get_context("spawn")
    start, queue = ctx.Event(), ctx.Queue()
    workers = [ctx.Process(target=_claim, args=(wire[0].database_path, start, queue, str(n))) for n in range(2)]
    for worker in workers:
        worker.start()
    start.set()
    for worker in workers:
        worker.join(40)
        assert worker.exitcode == 0
    assert sorted(queue.get(timeout=2)[1] for _ in workers) == ["", "quota_exhausted"]
    assert ledger() == [("Volc", "reserved")]
    assert VolcSearchProvider._reserve("Volc", 1, "retry") == (0, "quota_exhausted")


def test_http_and_web_are_independent(wire, monkeypatch):
    import json
    from data_provider import ifind_announcements as ann
    from datetime import datetime
    for key, value in dict(DATA_SOURCE_PROFILE="choice", ENABLE_IFIND_HTTP_API="true",
                           IFIND_HTTP_ANNOUNCEMENTS="true", IFIND_HTTP_REFRESH_TOKEN="fixture",
                           LLM_ZHIPU_API_KEY="", MINIMAX_API_KEYS="").items():
        monkeypatch.setenv(key, value)
    config = Config._load_from_env()
    monkeypatch.setattr(Config, "_instance", config)
    now = datetime.now(ann._SHANGHAI)
    rows = [["600519.SH", i, title, now.strftime("%Y-%m-%d %H:%M:%S"), now.date().isoformat()]
            for i, title in enumerate((ROW["Title"], "内部目录样本"), 1)]
    columns = dict(zip(ann._FIELDS, zip(*rows)))
    monkeypatch.setattr(ann.http, "_resolve_access_token", lambda *args, **kw: "test")
    monkeypatch.setattr(ann.http, "_http_api_curl_post", lambda *args, **kw:
                        (200, json.dumps({"errorcode": 0, "tables": [{"table": columns}]}).encode()))
    catalog = ann.report_catalog("600519", config)
    assert catalog["status"] == "ok" and not wire[1]
    titles = {item["title"] for item in catalog["items"]}
    service = get_search_service()
    assert service._providers[0].standby is None
    hits = service.search_stock_news("600519", "贵州茅台")
    web = {item.title for item in hits.results}
    assert titles & web == {ROW["Title"]} and titles - web == {"内部目录样本"}
    assert "内部" not in str(wire[1])
    config.volc_search_daily_limit = 0
    assert not get_search_service().is_available and ann.report_catalog("600519", config)["status"] == "ok"
    config.ifind_http_announcements = False
    assert ann.report_catalog("600519", config) is None and not get_search_service().is_available


def test_site_and_direct_routes(wire, monkeypatch):
    from src.agent.tools import supply_chain_tools, policy_minesweeper_tools
    monkeypatch.setattr("src.search_service.time.sleep", lambda _: None)
    supply_chain_tools._handle_search_semianalysis("HBM")
    assert wire[1][0]["Filter"]["Sites"] == "semianalysis.com"
    assert policy_minesweeper_tools._handle_search_company_announcements("600519", "贵州茅台")["provider"] == "Volc"
    service = get_search_service()
    assert service.search_stock_price_fallback("600519", "贵州茅台", max_attempts=1).success
    result = service.search_comprehensive_intel("600519", "贵州茅台", max_searches=2)
    assert len(result) == 2 and all(r.provider == "Volc" for r in result.values())
    assert ledger() == [("Volc", "success")] * 5
    assert service.batch_search([dict(code="600519", name="贵州茅台")])["600519"].provider == "Volc"


def test_last_fallback_and_duplicate_reservations(wire, monkeypatch):
    config, calls = wire
    config.zhipu_fallback_daily_limit = 1
    async def post(*args):
        return httpx.Response(503)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", post)
    service = get_search_service()
    response = service.search_stock_news("600519", "贵州茅台")
    assert [a["provider"] for a in response.attempts] == ["Volc", "Zhipu"]
    assert not service.search_stock_events("600519", "贵州茅台").success
    assert calls == ["web_search_prime"]
    assert VolcSearchProvider._reserve("Volc", 20, "duplicate")[0]
    assert VolcSearchProvider._reserve("Volc", 20, "duplicate") == (0, "in_flight")


def test_volc_secret_is_read_only_masked(tmp_path, monkeypatch):
    from src.core.config_manager import ConfigManager
    from src.services.system_config_service import SystemConfigService
    env = tmp_path / ".env"
    env.write_text("VOLC_SEARCH_API_KEY=private-fixture-token\n")
    monkeypatch.setenv("ENV_FILE", str(env))
    service = SystemConfigService(manager=ConfigManager(env_path=env))
    assert "private-fixture-token" not in str(service.export_env())
    result = service.get_config()
    item = next(i for i in result["items"] if i["key"] == "VOLC_SEARCH_API_KEY")
    assert item["is_masked"] and "private-fixture-token" not in str(result)


def test_import_cannot_grant_paid_access(tmp_path, monkeypatch):
    from src.core.config_manager import ConfigManager
    from src.services.system_config_service import ConfigValidationError, SystemConfigService
    env = tmp_path / ".env"
    env.write_text("VOLC_SEARCH_API_KEY=offline-key\nVOLC_SEARCH_DAILY_LIMIT=0\n")
    monkeypatch.setenv("ENV_FILE", str(env))
    manager = ConfigManager(env_path=env)
    service = SystemConfigService(manager=manager)
    with pytest.raises(ConfigValidationError):
        service.import_env(config_version=manager.get_config_version(), reload_now=False,
                           content="CODING_PLAN_SEARCH_PROVIDER=volc\nVOLC_SEARCH_DAILY_LIMIT=50\n")
    assert "50" not in env.read_text()


def test_no_private_clue_or_site_override(wire):
    from src.agent.tools import supply_chain_tools as tools
    from src.services.alphasift_service import _build_hotspot_event_routes_from_search
    assert tools._handle_search_clue_hype("我有1000股茅台成本1400元")["error"]
    assert not _build_hotspot_event_routes_from_search("我有1000股茅台成本1400元", wire[0])
    tools._handle_search_semianalysis("HBM site:example.org")
    assert not wire[1] and not ledger()


@pytest.mark.parametrize("param", ["%74oken", "sig", "auth_key", "OSSAccessKeyId", "X-Tos-Signature"])
def test_signed_result_not_dispatched_to_model(wire, monkeypatch, param):
    async def post(*args):
        rows = [dict(ROW, Url=ROW["Url"] + "?" + param + "=private")]
        return httpx.Response(200, json={"Result": {"WebResults": rows}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", post)
    result = get_search_service().search_stock_events("600519", "贵州茅台")
    assert not result.results and "private" not in str(result)
    assert len(ledger()) == 1


def test_drip_cannot_trigger_late_standby(wire, monkeypatch):
    import asyncio

    async def post(*args):
        await asyncio.sleep(5)
        return httpx.Response(503)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", post)
    service = get_search_service()
    assert not ledger()
    started = time.monotonic()
    token = request_deadline.set(started + 0.3)
    try:
        assert not service.search_stock_events("600519", "贵州茅台").success
    finally:
        request_deadline.reset(token)
    assert time.monotonic() - started < 2 and not wire[1]


def test_paid_hotspot_details_never_shared(wire):
    from src.services.alphasift_service import AlphaSiftService

    service = AlphaSiftService(wire[0])
    payload = dict(hotspots=["公开题材"], details={"公开题材": {"route": ["web"]}})
    assert service._cacheable_hotspots(payload) == {"hotspots": ["公开题材"]}
    assert "details" in payload


@pytest.mark.parametrize("status", [400, 403, 429])
def test_slow_error_body_cannot_authorize_standby(wire, monkeypatch, status):
    class Drip(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"quota"
            raise httpx.ReadTimeout("offline")

    async def post(*args):
        return httpx.Response(status, stream=Drip())

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", post)
    assert not get_search_service().search_stock_events("600519", "贵州茅台").success
    assert not wire[1] and len(ledger()) == 1


def test_dimension_cache_scopes(wire):
    from src.deep_research_dims.dim_cache import _cache_path
    cfg = wire[0]
    dims = ("business", "supply_chain", "intel", "us_china", "sentiment")
    original = [_cache_path("600519", dim) for dim in dims]
    raw = _cache_path("600519", "fundamental")
    cfg.volc_search_api_key = "other-fixture"
    assert all(_cache_path("600519", dim) != key and "fixture" not in key for dim, key in zip(dims, original))
    cfg.coding_plan_search_provider = "minimax"
    assert all(_cache_path("600519", dim) != key for dim, key in zip(dims, original))
    assert _cache_path("600519", "fundamental") == raw


def test_official_host_cannot_be_forged_by_label_or_query():
    from src.agent.tools.policy_minesweeper_tools import _is_official_announcement_source as official

    assert official("https://www.sse.com.cn/disclosure/123", "")
    assert not official("https://example.org/?source=sse.com.cn", "sse.com.cn")
    assert not official("https://notsse.com.cn/disclosure", "sse.com.cn")


def test_old_or_undated_clues_not_counted(wire, monkeypatch):
    from src.agent.tools.supply_chain_tools import _handle_search_clue_hype

    async def post(*args):
        return httpx.Response(200, json={"Result": {"WebResults": [
            dict(ROW, PublishTime="2007-01-01"), dict(ROW, PublishTime=None),
        ]}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", post)
    result = _handle_search_clue_hype("600519")
    assert len(ledger()) == 4 and result["total_mentions"] == 0
