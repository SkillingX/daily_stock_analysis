"""HTTP 公司、概念与估值，保留真实请求构造、解析、日历和消费入口。"""
from datetime import datetime
import json
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from data_provider import ifind_http_daily_adapter as http
from data_provider.ifind_fundamental_adapter import IfindFetcher, IfindSource
from src.agent.tools import cross_validation_helpers, data_tools
from src.config import Config, ordinary_financial_scope
from src.core.research_run import ResearchRun
from src.services import sector_analysis_service as sector, sector_sw_market as sw
from tests._network_guard import network_guard  # noqa: F401

NOW = datetime(2026, 10, 13, 10)
CODE = "600519"


@pytest.fixture
def sample(monkeypatch):
    cfg = Config(data_source_profile="choice", enable_ifind_http_api=True, ifind_http_profile_first=True,
                 ifind_http_refresh_token="fixture", ifind_mcp_token="stale", ifind_mcp_endpoint="https://fixture.invalid")
    monkeypatch.setattr(Config, "_instance", cfg)
    calls = []
    fixtures = {
        "history": {"open": [5], "high": [6], "low": [4], "close": [5], "volume": [1000], "amount": [5000]},
        "valuation": {"ths_pe_ttm_stock": [21.1], "ths_pb_mrq_stock": [6.4], "ths_pb_latest_stock": [2.5],
                      "ths_market_value_stock": [5000], "ths_current_mv_stock": [4000]},
        "sector_sw_industry": {"ths_the_sw_industry_stock": ["食品饮料"]},
        "concepts": {"ths_the_concept_stock": ["白酒,国企,白酒"], "ths_the_sw_industry_stock": ["其他"]},
        "company_profile": {"ths_stock_short_name_stock": ["贵州茅台"], "ths_corp_profile_stock": ["公司资料"]},
    }
    overrides = {}

    def wire(url, headers, body, *, label):
        params = json.loads(body)
        calls.append((label, params))
        entry = {"thscode": params["codes"], "table": fixtures[label]}
        payload = {"errorcode": 0, "tables": [entry]}
        if label == "history":
            entry["time"] = ["2026-10-12"]
        if label == "valuation":
            groups = []
            for item in params["indipara"]:
                indicator = item["indicator"]
                echo = [{"name": "FD0" if indicator == "ths_pb_mrq_stock" else "FTRADEDATE",
                         "value": item["indiparams"][0]}]
                if indicator == "ths_pe_ttm_stock":
                    echo.append({"name": "TTMBD", "value": item["indiparams"][1]})
                groups.append({"function": indicator, "params": echo})
            payload["inputParams"] = {"params": groups}
        if label in overrides:
            overrides[label](payload)
        return 200, json.dumps(payload).encode()

    for module in (http, sw):
        monkeypatch.setattr(module, "_resolve_access_token", lambda *a, **kw: "fixture")
        monkeypatch.setattr(module, "_http_api_curl_post", wire)
    monkeypatch.setattr(IfindFetcher, "query", lambda *a, **kw: pytest.fail("MCP disabled"))
    return SimpleNamespace(config=cfg, calls=calls, fixtures=fixtures, overrides=overrides)


def _info():
    return http.ifind_http_current_info(CODE, deadline=monotonic()+12, current_time=NOW)


def test_observation_and_scope(sample):
    cfg = sample.config
    baseline = cfg.financial_cache_contract
    with ordinary_financial_scope():
        assert cfg.http_profile_active and cfg.financial_cache_contract != baseline
        assert not http.http_financial_participation_active()
        info = _info()
    assert cfg.financial_cache_contract == baseline
    assert [label for label, _ in sample.calls] == ["history", "valuation", "sector_sw_industry"]
    assert sample.calls[0][1]["functionpara"]["CPS"] == "1"
    assert sample.calls[1][1]["indipara"][0]["indiparams"] == ["20261012", "101"]
    assert info["industry"]["classification_version"] == sw.SW_L1_DIRECTORY_VERSION
    assert info["industry"]["date_basis"] == "requested"
    values = info["valuation"]
    assert values["pb_ratio"].caliber == "MRQ" and values["pb_ratio"].value == 6.4
    assert values["pe_ratio"].caliber == "TTM"
    assert values["circ_mv"].currency == "CNY" and values["total_mv"].value == 5000
    assert all(r.observed_at == "2026-10-12" and r.source_family == "ths" for r in values.values())


@pytest.mark.parametrize("case", ["suspended", "other", "future", "echo", "missing_pb", "units"])
def test_valuation_conflicts_do_not_change_industry(sample, case):
    if case == "suspended":
        sample.fixtures["history"]["volume"] = [None]
    elif case == "other":
        sample.overrides["valuation"] = lambda p: p["tables"][0].update(thscode="000001.SZ")
    elif case == "future":
        sample.overrides["history"] = lambda p: p["tables"][0].update(time=["2026-10-13"])
    elif case == "echo":
        sample.overrides["valuation"] = lambda p: p["inputParams"]["params"][0]["params"][0].update(value="20261013")
    elif case == "missing_pb":
        del sample.fixtures["valuation"]["ths_pb_mrq_stock"]
    else:
        sample.overrides["valuation"] = lambda p: p.update(currency="USD")
    info = _info()
    assert info["industry"]["name"] == "食品饮料"
    expected = {"echo": {"pe_ratio"}, "missing_pb": {"pb_ratio"}, "units": {"total_mv", "circ_mv"}}
    assert set(info["rejections"]) == expected.get(case, set(http._VALUATION_INDICATORS))
    assert set(info["valuation"]) == set(http._VALUATION_INDICATORS) - set(info["rejections"])


def test_concepts_shared_and_company_name(sample):
    with ResearchRun(60).bind():
        agent = data_tools._concept_membership(CODE, monotonic()+15)
        profile = http.company_profile_with_fallback(CODE, deadline=monotonic()+15,
                                                     mcp_token=None, mcp_endpoint=None, mcp_timeout=10)
    result = sector._concepts_pillar(CODE, budget=sector.ReportBudget(15))
    assert result["items"] == agent["concepts"] and [i["name"] for i in result["items"]] == ["白酒", "国企"]
    assert profile.facts["name"].value == "贵州茅台" and profile.facts["name"].observed_at is None
    sample.config.ifind_http_profile_first = False
    assert not sector._concepts_pillar(CODE, budget=sector.ReportBudget(15))["items"]
    assert len(sample.calls) == 3


def test_disabled_mcp_no_cached_validator_egress(sample):
    client = IfindFetcher("https://fixture.invalid", "stale")
    client.fetch = Mock(side_effect=AssertionError("outbound"))
    cached = IfindSource(client)
    assert cached.read(CODE, "pe_ratio") is None
    client.fetch.assert_not_called()
    sample.config.data_source_profile = "legacy"
    assert not any(isinstance(s, IfindSource) for s in cross_validation_helpers._build_sources(sample.config))


def test_profile_frozen_day_and_cache_isolation(sample):
    from datetime import date
    from src.services.history_loader import set_frozen_target_date, reset_frozen_target_date
    from src.deep_research_dims.context import stage0_fundamental_cache_key

    cfg = sample.config
    plain = stage0_fundamental_cache_key(cfg, CODE)
    with ordinary_financial_scope():
        token = set_frozen_target_date(date(2026, 10, 12))
        try:
            key = stage0_fundamental_cache_key(cfg, CODE)
            assert "20261012" in key and key != plain
            assert _info()["requested_date"] == "2026-10-12"
            assert "20261012" in cfg.financial_cache_contract
        finally:
            reset_frozen_target_date(token)
        token = set_frozen_target_date(date(2026, 10, 9))
        try:
            assert stage0_fundamental_cache_key(cfg, CODE) != key
            assert _info()["requested_date"] == "2026-10-09"
            assert sample.calls[-2][1]["startdate"] == "2026-10-09"
        finally:
            reset_frozen_target_date(token)


@pytest.mark.parametrize("identity", ["000001.SH", "600519.SZ"])
def test_manager_refuses_exchange_mismatch_before_cache(sample, identity):
    from data_provider.base import DataFetcherManager
    sample.config.enable_fundamental_pipeline = True
    manager = DataFetcherManager.__new__(DataFetcherManager)
    with ordinary_financial_scope():
        result = manager.get_fundamental_context(identity)
    assert "identity mismatch" in str(result["valuation"]["errors"])
    assert not sample.calls


@pytest.mark.parametrize("scheduled", [True, False])
def test_pipeline_concepts_scope(sample, scheduled):
    from tests.test_pipeline_market_phase_context import _make_pipeline, ReportType

    pipeline = _make_pipeline()
    pipeline.scheduled_run = scheduled
    pipeline.query_source = "cli"
    pipeline.fetcher_manager.get_fundamental_context.return_value = {"belong_boards": []}
    pipeline.analyze_stock(CODE, ReportType.SIMPLE, "profile")
    assert [k for k, _ in sample.calls] == ([] if scheduled else ["concepts"])


def test_agent_profile_does_not_enable_finance(sample, monkeypatch):
    from src.config import agent_profile_scope
    sample.config.ifind_http_financial_first = True
    manager = Mock()
    manager._run_with_timeout.return_value = ("贵州茅台", None, 0)
    observed = []

    def check(code):
        observed.append((sample.config.http_profile_active, http.http_financial_participation_active()))
        return {"stock_name": "贵州茅台"}
    manager.get_fundamental_context.side_effect = check
    monkeypatch.setattr(data_tools, "_get_fetcher_manager", lambda: manager)
    assert data_tools._handle_get_stock_info(CODE)["name"] == "贵州茅台"
    manager._run_with_timeout.assert_not_called()
    with agent_profile_scope(False):
        data_tools._handle_get_stock_info(CODE)
    assert observed == [(True, False), (False, False)]
    assert [k for k, _ in sample.calls] == ["concepts"]


def test_unit_percentage_not_a_multiple(sample):
    sample.overrides["valuation"] = lambda p: p.update(unit="%")
    assert _info()["rejections"]["pb_ratio"] == ("unit_incompatible",)


@pytest.mark.parametrize("identity", ["000001.SH", "600519.SZ"])
def test_explicit_identity_rejected_before_reports_and_agent(sample, identity):
    from src.services import deep_research_service as deep, fundamentals_service as fundamentals
    sample.config.enable_ifind_mcp = True
    for function in (deep.normalize_a_share, fundamentals.generate_fundamentals_report,
                     sector.generate_report, data_tools._handle_get_stock_info):
        with pytest.raises(ValueError):
            function(identity)
    assert not data_tools._concept_membership(identity, monotonic()+10)["concepts"]
    assert not sample.calls


def test_deep_manager_keeps_pb_gap_without_latest_or_choice(sample, monkeypatch):
    from data_provider.base import DataFetcherManager
    from data_provider.choice_adapter import ChoiceAdapter
    from data_provider.cross_source_validator import SourceReadError
    from src.core.trading_calendar import recent_completed_trading_sessions
    from tests.test_ifind_http_financial_manager import Q3, _http_payload, _stub_capital_chain

    cfg = sample.config
    cfg.enable_fundamental_pipeline = cfg.enable_ifind_mcp = True
    cfg.financial_primary_source = "ifind"
    _stub_capital_chain(monkeypatch)
    del sample.fixtures["valuation"]["ths_pb_mrq_stock"]
    sample.fixtures["company_profile"].update(
        ths_actual_controller_stock=["股东"], ths_actual_controller_type_stock=["性质"],
        ths_mo_product_name_stock=["产品"], ths_main_businuess_stock=["主营"],
    )
    sample.fixtures["finance"] = json.loads(_http_payload(Q3, "600519.SH", "20261031"))["tables"][0]["table"]
    dates = recent_completed_trading_sessions("cn", 1)
    sample.overrides["history"] = lambda p: p["tables"][0].update(time=[dates[0].isoformat()])

    def mcp(self, tool, question, **kwargs):
        assert tool != "get_stock_info", "latest PB / redundant company fallback"
        raise SourceReadError("ifind", "timeout")

    monkeypatch.setattr(IfindFetcher, "query", mcp)
    monkeypatch.setattr(ChoiceAdapter, "_native_request", lambda *a, **kw: pytest.fail("Choice egress"))
    with ResearchRun(60).bind():
        result = DataFetcherManager().get_fundamental_context(CODE, budget_seconds=30, include_sector_flows=False)
    valuation = result["valuation"]["data"]
    assert valuation["pe_ratio"] == 21.1 and valuation["pb_ratio"] is None
    assert result["stock_name"] == "贵州茅台"
    assert result["research"]["industry_ifind"]["name"] == "食品饮料"
    assert [label for label, _ in sample.calls].count("valuation") == 1
