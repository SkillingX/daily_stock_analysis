"""仅标准 HTTP 的主源组合与禁用 MCP 的出站边界。"""
from dataclasses import replace
from time import monotonic

import pytest

from data_provider.capital_flow_provider import get_main_inflow_cumulative
from data_provider.cross_source_validator import SourceReadError
from data_provider.ifind_fundamental_adapter import IfindFetcher
from scripts.probe_data_sources import probe_ifind
from src.config import Config, agent_profile_scope, ordinary_financial_scope
from src.services import mcp_client


@pytest.fixture
def http_only(monkeypatch):
    cfg = Config(
        data_source_profile="choice", financial_primary_source="ifind",
        ifind_mcp_endpoint="https://fixture.invalid", ifind_mcp_token="stale",
        enable_ifind_http_api=True, ifind_http_refresh_token="fixture",
        ifind_http_daily_first=True, ifind_http_financial_first=True,
        ifind_http_profile_first=True, ifind_http_details_first=True,
    )
    monkeypatch.setattr(Config, "_instance", cfg)
    return cfg


def test_primary_modes_and_contracts(http_only):
    dual = replace(http_only, enable_ifind_mcp=True)
    off = Config(data_source_profile="choice")
    mcp = replace(off, financial_primary_source="ifind", enable_ifind_mcp=True,
                  ifind_mcp_endpoint="https://fixture.invalid", ifind_mcp_token="fixture")
    modes = [http_only, dual, off, mcp]
    assert len({c.data_source_contract for c in modes}) == 4
    with ordinary_financial_scope():
        assert len({c.financial_cache_contract for c in modes}) == 4
    assert not http_only.ordinary_http_financial_active
    with agent_profile_scope():
        assert http_only.ordinary_http_financial_active
        assert dual.ordinary_http_financial_active
    for field in ("daily", "financial", "profile", "details"):
        with pytest.raises(ValueError, match="FINANCIAL_PRIMARY_SOURCE"):
            replace(http_only, **{f"ifind_http_{field}_first": False})
    with pytest.raises(ValueError, match="FINANCIAL_PRIMARY_SOURCE"):
        replace(off, financial_primary_source="ifind")
    with pytest.raises(ValueError):
        replace(http_only, ifind_http_refresh_token=" ")


def test_disabled_mcp_never_dispatches_even_after_reload(http_only, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ENV_FILE", str(tmp_path / "empty"))
    from scripts import probe_e2e_cross_validate as probe

    def forbidden(*args, **kwargs):
        pytest.fail("disabled MCP reached transport")

    monkeypatch.setattr(mcp_client, "call_mcp_tool", forbidden)
    client = IfindFetcher(http_only.ifind_mcp_endpoint, http_only.ifind_mcp_token)
    monkeypatch.setattr(IfindFetcher, "_instance", client)
    monkeypatch.setattr(IfindFetcher, "fetch_main_inflow_series", forbidden)
    monkeypatch.setenv("IFIND_MCP_ENDPOINT", "https://fixture.invalid")
    monkeypatch.setenv("IFIND_MCP_TOKEN", "stale")
    for cfg in (http_only, Config()):
        monkeypatch.setattr(Config, "_instance", cfg)
        assert not probe_ifind()["available"]
        with pytest.raises(SourceReadError, match="invalid_configuration"):
            client.query("fixture", "fixture")
        get_main_inflow_cumulative("600519", deadline=monotonic() + 2, allow_choice_fallback=False)
    monkeypatch.setattr(probe.IfindFetcher, "get_instance", forbidden)
    monkeypatch.setattr(probe.MXSource, "read", lambda *args, **kwargs: None)
    probe.main()


def test_scheduler_reload_rotates_credentials(http_only, monkeypatch, tmp_path):
    monkeypatch.setenv("ENV_FILE", str(tmp_path / "empty"))
    monkeypatch.setattr(IfindFetcher, "_instance", None)
    for k, v in {
        "DATA_SOURCE_PROFILE": "choice", "FINANCIAL_PRIMARY_SOURCE": "ifind",
        "IFIND_MCP_ENDPOINT": "https://fixture.invalid", "IFIND_HTTP_REFRESH_TOKEN": "fixture",
        "ENABLE_IFIND_HTTP_API": "true", "IFIND_HTTP_DAILY_FIRST": "true", "IFIND_HTTP_DETAILS_FIRST": "true",
        "IFIND_HTTP_PROFILE_FIRST": "true", "IFIND_HTTP_FINANCIAL_FIRST": "true",
    }.items():
        monkeypatch.setenv(k, v)
    for enabled, key in (("true", "first"), ("false", "first"), ("true", "second")):
        monkeypatch.setenv("ENABLE_IFIND_MCP", enabled)
        monkeypatch.setenv("IFIND_MCP_TOKEN", key)
        config = Config.reload_for_scheduler()
        assert config.http_profile_enabled and config.http_details_enabled
        assert IfindFetcher.get_instance()._token == (key if enabled == "true" else "")


def test_agent_flow_scope_and_scheduled_choice(http_only, monkeypatch):
    from src.agent.tools import data_tools
    from data_provider import capital_flow_provider as flow
    from data_provider.ifind_http_daily_adapter import http_financial_participation_active

    calls = []

    def capture(*args, **kwargs):
        calls.append(http_financial_participation_active())
        return {"status": "not_supported", "data": {}}

    monkeypatch.setattr(data_tools._get_fetcher_manager(), "get_capital_flow_context", capture)
    data_tools._handle_get_capital_flow("600519")
    with agent_profile_scope(False):
        data_tools._handle_get_capital_flow("600519")
    assert calls == [True, False]
    monkeypatch.setattr(flow, "_choice_main_inflow_cumulative", lambda *a, **kw: {"status": "ok", "errors": []})
    assert get_main_inflow_cumulative("600519") == {"status": "ok", "errors": []}


def test_financial_contract_and_cache(http_only, monkeypatch, tmp_path):
    from pydantic import ValidationError
    from src.schemas.financial_analysis import FinancialAnalysis
    from tests.test_financial_analysis_schemas import _valid_analysis
    from src.deep_research_dims import dim_cache

    monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path))
    dim_cache.save_cached_dim("600519", "fundamental", {"status": "ok"})
    assert dim_cache.load_cached_dim("600519", "fundamental") is None
    with ordinary_financial_scope():
        for contract in (http_only.financial_cache_contract, replace(http_only, enable_ifind_mcp=True).financial_cache_contract,
                         "choice-v4-ifind-financial-v1-primary-ifind-v1-ifind-daily-cashqfq-v1", "legacy"):
            assert FinancialAnalysis(**_valid_analysis(), data_contract=contract).data_contract == contract
        with pytest.raises(ValidationError):
            FinancialAnalysis(**_valid_analysis(), data_contract=http_only.financial_cache_contract + "-http-fin-v1")


def test_http_auth_failure_never_uses_disabled_mcp(http_only, monkeypatch):
    from data_provider import ifind_http_daily_adapter as http

    def reject(*args, **kwargs):
        raise http.DataFetchError("ifind http authentication failed")

    monkeypatch.setattr(http, "_resolve_access_token", reject)
    monkeypatch.setattr(IfindFetcher, "query", lambda *a, **kw: pytest.fail("unexpected MCP"))
    with ordinary_financial_scope(), pytest.raises(SourceReadError):
        http.financial_snapshot_with_fallback(
            "600519", None, deadline=monotonic() + 10, mcp_endpoint=http_only.ifind_mcp_endpoint,
            mcp_token=http_only.ifind_mcp_token, mcp_timeout=30,
        )


@pytest.mark.parametrize("finance_only", [True, False])
def test_scheduled_supply_chain_uses_http_without_overriding_explicit_denial(http_only, monkeypatch, finance_only):
    if finance_only:
        http_only = replace(http_only, enable_ifind_mcp=True, ifind_http_profile_first=False, ifind_http_details_first=False)
        monkeypatch.setattr(Config, "_instance", http_only)
    from src.agent.tools import supply_chain_tools as tools
    from src.services.supply_chain_report_service import SupplyChainReportService

    monkeypatch.setattr(tools, "_STOCK_INFO_CACHE", {})
    monkeypatch.setattr(tools, "_STOCK_INFO_INFLIGHT", {})

    @agent_profile_scope()
    def fetch(code):
        return {"http": http_only.ordinary_http_financial_active}

    monkeypatch.setattr(tools, "_fetch_real_stock_info_uncached", fetch)
    assert tools._fetch_real_stock_info("600519")["http"]
    seen = []

    def generate(self, **kwargs):
        seen.append(tools._fetch_real_stock_info("600519")["http"])
        return {"status": "failed", "report_id": None}

    monkeypatch.setattr(SupplyChainReportService, "generate_report", generate)
    service = object.__new__(SupplyChainReportService)
    service.generate_report_async("600519", "贵州茅台", "fixture")
    with agent_profile_scope(False):
        service.generate_report_async("600519", "贵州茅台", "fixture")
    assert seen == [True, False]
    assert tools._fetch_real_stock_info("600519")["http"]


@pytest.mark.parametrize("defect", ["", "unit", "amount", "ticker", "duplicate", "future", "missing", "currency", "no_export", "timeout", "broken_preview", "oserror"])
def test_dual_flow_verifies_unscaled_export(http_only, monkeypatch, defect):
    from datetime import datetime
    from src.core import trading_calendar
    from src.core.research_run import ResearchRun
    from src.patches.eastmoney_patch import request_deadline
    from data_provider import ifind_daily_adapter
    from data_provider.ifind_fundamental_adapter import IfindData

    monkeypatch.setattr(Config, "_instance", replace(http_only, enable_ifind_mcp=True))
    monkeypatch.setattr(trading_calendar, "get_market_now", lambda market: datetime(2026, 12, 31, 19))
    url = "https://o.thsi.cn/ifind-python-aime-tools-service.result-cache/query_result_123.csv"
    data = IfindData(
        answer="|证券代码|证券简称|日期|主力净流入额（单位：亿元）|\n|---|---|---|---|\n"
               "|600519.SH|贵州茅台|20261231|-0.1981|\n|600519.SH|贵州茅台|20261230|1.6367|\n"
               + (url if defect != "no_export" else ""),
        indicators_params={"主力净流入额": {"单位": "万元" if defect == "unit" else " 元",
                                       "币种": "USD" if defect == "currency" else "CNY"}},
    )
    if defect == "broken_preview":
        data = data.model_copy(update={"answer": data.answer.replace("1.6367|", "1.6367|extra|")})
    calls = []
    limit = monotonic() + 10

    def query(self, tool, question, *, deadline):
        assert deadline <= limit and "20261231" in question
        calls.append(tool)
        return data

    def download(link):
        assert link == url and request_deadline.get() <= limit
        calls.append("csv")
        if defect == "timeout":
            raise TimeoutError()
        if defect == "oserror":
            raise OSError("private export URL")
        row = "600519.SH,贵州茅台,20261231,-19808013.73\n"
        first = {"amount": row.replace("-19808013.73", "-0.1981"), "ticker": row.replace("SH", "SZ"),
                 "duplicate": row * 2, "future": row.replace("20261231", "20270101"), "missing": ""}.get(defect, row)
        return "证券代码,证券简称,日期,主力净流入额\n" + first + "600519.SH,贵州茅台,20261230,163672459.08\n"

    monkeypatch.setattr(IfindFetcher, "query", query)
    monkeypatch.setattr(ifind_daily_adapter, "stream_export_csv", download)
    fetcher = IfindFetcher.get_instance()
    with ResearchRun(20).bind():
        if defect:
            reason = {"timeout": "timeout", "oserror": "source_error"}.get(defect, "invalid_response")
            with pytest.raises(SourceReadError, match=reason):
                fetcher.fetch_main_inflow_series("600519", deadline=limit)
        else:
            for _ in range(2):
                assert fetcher.fetch_main_inflow_series("600519", deadline=limit) == [
                    ("2026-12-31", -19808013.73), ("2026-12-30", 163672459.08)]
            assert calls == ["get_stock_performance", "csv"]
    assert request_deadline.get() is None


def test_flow_waiter_timeout_is_not_cancellation(http_only, monkeypatch):
    from src.core.research_run import ResearchRun, ResearchStopped
    from src.patches.eastmoney_patch import request_deadline

    monkeypatch.setattr(Config, "_instance", replace(http_only, enable_ifind_mcp=True))
    fetcher = IfindFetcher.get_instance()

    def timeout(*args, **kwargs):
        raise TimeoutError()

    run = ResearchRun(20)
    with run.bind():
        monkeypatch.setattr(ResearchRun, "single_fetch", timeout)
        with pytest.raises(SourceReadError, match="timeout"):
            fetcher.fetch_main_inflow_series("600519")
        run.stop("cancelled")
        with pytest.raises(ResearchStopped):
            fetcher.fetch_main_inflow_series("600519")
    assert request_deadline.get() is None


@pytest.mark.parametrize("stock", ["000001.SH", "600519.SZ", "sh000001", "SZ600519"])
def test_exchange_mismatch_refused_before_cache_or_supplement(http_only, monkeypatch, stock):
    from data_provider.base import DataFetcherManager
    from src.agent.tools import data_tools
    from src.services.stock_code_utils import normalize_research_code

    config = replace(http_only, enable_ifind_mcp=True, enable_fundamental_pipeline=True,
                     ifind_http_profile_first=False, ifind_http_details_first=False)
    monkeypatch.setattr(Config, "_instance", config)
    manager = DataFetcherManager.__new__(DataFetcherManager)
    monkeypatch.setattr(data_tools, "_get_fetcher_manager", lambda: pytest.fail("must reject before manager"))
    assert normalize_research_code(stock) is None
    with pytest.raises(ValueError):
        data_tools._handle_get_stock_info(stock)
    assert data_tools._handle_get_capital_flow(stock)["status"] == "not_supported"
    assert manager.get_capital_flow_context(stock)["status"] == "not_supported"
    assert get_main_inflow_cumulative(stock)["status"] == "not_supported"
    with ordinary_financial_scope():
        assert "identity mismatch" in str(manager.get_fundamental_context(stock))


def test_same_manager_and_validator_use_reloaded_account(http_only, monkeypatch):
    from data_provider.base import DataFetcherManager
    from data_provider.ifind_fundamental_adapter import IfindSource
    from data_provider import ifind_daily_adapter as daily
    from types import SimpleNamespace

    sent = []

    async def transport(endpoint, token, tool, arguments, *, timeout_seconds, deadline):
        sent.append((endpoint, token, timeout_seconds))
        return SimpleNamespace(structuredContent={"code": 1, "msg": "ok", "data": {"answer": "fixture"}})

    monkeypatch.setattr(IfindFetcher, "_instance", None)
    monkeypatch.setattr(mcp_client, "call_mcp_tool", transport)
    monkeypatch.setattr(daily, "daily_routing", lambda *a: ("600519.SH", "2026-12-31"))
    manager = DataFetcherManager.__new__(DataFetcherManager)
    validator = IfindSource(from_config=True)
    for key, seconds in (("first", 30), ("second", 7)):
        cfg = replace(http_only, enable_ifind_mcp=True, ifind_mcp_token=key,
                      ifind_mcp_endpoint=f"https://{key}.invalid", ifind_mcp_timeout_seconds=seconds)
        monkeypatch.setattr(Config, "_instance", cfg)
        client, _, _ = manager._prepare_ifind_daily_attempt("600519", None)
        client._query_daily_mcp("fixture")
        validator.read("600519", "pe_ratio")
        assert sent[-2:] == [(cfg.ifind_mcp_endpoint, key, seconds)] * 2
        monkeypatch.setattr(Config, "_instance", http_only)
        assert not client.available and not validator.available
        assert manager._prepare_ifind_daily_attempt("600519", None) is None
    assert len(sent) == 4


def test_legacy_validator_rebuilds_after_scheduler_switch(http_only, monkeypatch, tmp_path):
    from src.agent.tools import cross_validation_helpers as validators, data_tools
    from types import SimpleNamespace

    monkeypatch.setattr(validators, "_validator_instance", None)
    monkeypatch.setattr(data_tools, "_fetcher_manager_singleton", None)
    monkeypatch.setattr(data_tools, "_get_fetcher_manager", lambda: SimpleNamespace(_mx_source=None))
    for key, value in {
        "ENV_FILE": str(tmp_path / "empty"), "DATA_SOURCE_PROFILE": "legacy",
        "DEEP_RESEARCH_CROSS_VALIDATE": "true", "IFIND_MCP_ENDPOINT": "https://fixture.invalid",
        "IFIND_MCP_TOKEN": "fixture", "FINANCIAL_PRIMARY_SOURCE": "choice", "ENABLE_IFIND_HTTP_API": "false",
    }.items():
        monkeypatch.setenv(key, value)
    for enabled in (False, True, False):
        monkeypatch.setenv("ENABLE_IFIND_MCP", str(enabled))
        Config.reload_for_scheduler()
        names = [s.name for s in validators._get_validator()._sources]
        assert ("ifind" in names) == enabled


def test_research_rejects_mismatch_even_without_first_flags(http_only, monkeypatch):
    from src.services.deep_research_service import normalize_a_share
    from src.services import financial_analysis_service as finance

    cfg = replace(http_only, enable_ifind_mcp=True, ifind_http_daily_first=False,
                  ifind_http_financial_first=False, ifind_http_profile_first=False, ifind_http_details_first=False)
    monkeypatch.setattr(Config, "_instance", cfg)
    monkeypatch.setattr(finance, "generate_report", lambda *a, **kw: pytest.fail("wrong security"))
    for code in ("000001.SH", "600519.SZ"):
        with pytest.raises(ValueError):
            normalize_a_share(code)
        assert finance.ensure_specialty_for_deep_research(code, "fixture")["status"] == "not_generated"
    assert normalize_a_share("600519.SS") == "600519"
    assert normalize_a_share("920748.BJ") == "920748"


@pytest.mark.parametrize("case", [
    "未查询到数据", "未检索到数据", "暂无查询结果", "查询结果为空", "again", "quota", "unit",
    "identity", "cancel", "timeout", "http_503", "http_429", "authentication_failed", "unknown",
])
def test_report_flow_recovery_shared_with_original_deadline(http_only, monkeypatch, case):
    from src.core.research_run import ResearchRun, ResearchStopped

    monkeypatch.setattr(Config, "_instance", replace(http_only, enable_ifind_mcp=True))
    run = ResearchRun(15)
    fetcher = IfindFetcher.get_instance()
    limit = monotonic() + 10
    calls = []
    table = "|证券代码|日期|主力净流入额（单位：元）|\n|---|---|---|\n|600519.SH|20261231|-19808013.73|"

    recover = case in {"未查询到数据", "未检索到数据", "暂无查询结果", "查询结果为空", "timeout", "http_503"}

    async def reply(tool, question, *, deadline):
        calls.append((question, deadline))
        if len(calls) == 1 and case in ("timeout", "http_503", "http_429", "authentication_failed"):
            raise SourceReadError("ifind", case)
        if case == "cancel":
            run.stop("cancelled")
        answer = {"quota": "额度耗尽", "identity": table.replace("600519", "600520"),
                  "unit": table.replace("单位：元", "单位：股"), "again": "未查询到数据"}.get(case, case)
        if recover and len(calls) == 2:
            answer = table
        return {"code": 1, "data": {"answer": answer}}

    monkeypatch.setattr(fetcher, "_async_query", reply)
    with run.bind():
        for _ in range(2):
            if recover:
                assert fetcher.fetch_main_inflow_series("600519", deadline=limit) == [("2026-12-31", -19808013.73)]
            else:
                with pytest.raises(ResearchStopped if case == "cancel" else SourceReadError):
                    fetcher.fetch_main_inflow_series("600519", deadline=limit)
    assert len(calls) == (2 if recover or case == "again" else 1)
    assert all(deadline <= limit for _, deadline in calls)


@pytest.mark.parametrize("channel", ["api", "mcp", None])
def test_ordinary_ifind_cache_refreshes_after_close(http_only, monkeypatch, channel):
    from datetime import date
    from time import time
    from data_provider.base import DataFetcherManager
    from src.core import trading_calendar

    # 固定资料缓存分区，单独覆盖资金跨收盘的校验。
    cfg = replace(http_only, enable_ifind_mcp=True, ifind_http_profile_first=False, ifind_http_details_first=False)
    monkeypatch.setattr(Config, "_instance", cfg)
    manager = DataFetcherManager()
    flow = {"source": "ifind", "as_of_date": "2026-12-30", "expected_date": "2026-12-30"}
    if channel:
        flow["channel"] = channel
    old = {"capital_flow": {"data": {"stock_flow": flow}}}
    with ordinary_financial_scope():
        key = f"{cfg.financial_cache_contract}|{manager._get_fundamental_cache_key('600519', 10)}|d0"
        manager._fundamental_cache[key] = {"ts": time(), "context": old}
        monkeypatch.setattr(manager, "_build_choice_fundamental_context_uncached", lambda *a, **kw: {"fresh": True})
        monkeypatch.setattr(trading_calendar, "recent_completed_trading_sessions", lambda *a, **kw: [date(2026, 12, 30)])
        assert manager._build_choice_fundamental_context("600519", 10) == old
        monkeypatch.setattr(trading_calendar, "recent_completed_trading_sessions", lambda *a, **kw: [date(2026, 12, 31)])
        assert manager._build_choice_fundamental_context("600519", 10) == {"fresh": True}
