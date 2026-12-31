"""HTTP 明细的真实适配、报告级共享、预算和消费入口，只替换供应商传输。"""
import json
from datetime import date
from decimal import Decimal
from time import monotonic
from types import SimpleNamespace

import pytest

from data_provider import ifind_http_daily_adapter as http, ifind_http_details as detail
from data_provider.base import DataFetcherManager
from data_provider.ifind_fundamental_adapter import IfindFetcher, IfindShareholders, shareholder_concentration_change
from data_provider.mx_data_adapter import financial_refresh
from src.agent.deep_research import explore_agents
from src.agent.tools import data_tools
from src.config import Config, ordinary_financial_scope
from src.core.research_run import ResearchRun, ResearchStopped
from src.patches.eastmoney_patch import request_deadline
from tests._network_guard import network_guard  # noqa: F401

CODE = "600519"
DAY = "2025-12-31"


@pytest.fixture
def sample(monkeypatch):
    cfg = Config(data_source_profile="choice", enable_ifind_http_api=True, ifind_http_details_first=True,
                 ifind_http_refresh_token="fixture", ifind_mcp_endpoint="https://fixture.invalid",
                 ifind_mcp_token="stale", ifind_mcp_timeout_seconds=0.01, ifind_http_timeout_seconds=20,
                 enable_fundamental_pipeline=True, deep_research_cross_validate=False)
    monkeypatch.setattr(Config, "_instance", cfg)
    monkeypatch.setattr(detail, "observation_day", lambda: date(2026, 11, 5))
    monkeypatch.setattr(http, "_resolve_access_token", lambda *a, **kw: "token")
    monkeypatch.setattr(IfindFetcher, "query", lambda *a, **kw: pytest.fail("disabled MCP"))
    state = SimpleNamespace(cfg=cfg, calls=[], mutate=None, manager=DataFetcherManager())

    # This manager already owns its AkShare adapter before _stub_capital_chain
    # replaces the constructor. Keep unrelated earnings/dividend calls offline.
    monkeypatch.setattr(state.manager._fundamental_adapter, "_call_df_candidates",
                        lambda candidates: (None, None, ["test:offline"]))

    def wire(url, headers, body, *, label):
        params = json.loads(body)
        request = {v["indicator"]: v["indiparams"] for v in params["indipara"]}
        period = request[detail._DISCLOSED][0]
        rank = int(request[detail._HOLDERS[0]][1]) if label == "holders" else 0
        state.calls.append((label, period, rank, request_deadline.get()))
        prior = period == "20241231"
        result = {detail._DISCLOSED: ["20261030" if period == "20260930" else "20250401" if prior else "20260401"]}
        if rank:
            count = 101 - rank
            name = f"股东{11-rank if prior else rank}"
            result.update(dict(zip(detail._HOLDERS, [[name], [count], [count / 100]])))
            result.update({detail._TOP_TEN: [9.55], detail._CAPITAL: [10000]})
        else:
            result.update(dict(zip(detail._PRODUCTS.values(), [["旧甲;乙" if prior else "甲;乙"], ["100;200"],
                                                                ["70;100"], ["30;100"], ["30;50"]])))
            result.update({detail._REVENUE: [300], detail._COST: [170]})
        groups = []
        for indicator, args in request.items():
            if indicator in detail._HOLDERS or indicator == detail._CAPITAL:
                keys = ["FD", "FO"]
            elif indicator in detail._PRODUCTS.values():
                keys = ["FDREPORT", "FO" if "gross_rate" in indicator or "profit" in indicator else "F22", "FL", "FJ"]
            else:
                keys = ["FDREPORT", "FL"]
            groups.append({"function": indicator, "params": [{"name": k, "value": v} for k, v in zip(keys, args)]})
        response = {"errorcode": 0, "inputParams": {"params": groups}, "tables": [{"thscode": params["codes"], "table": result}]}
        if state.mutate:
            state.mutate(response, result, rank)
        return 200, json.dumps(response).encode()

    # 仅替换供应商 HTTP 传输。
    monkeypatch.setattr(http, "_http_api_curl_post", wire)
    return state


def read(sample, section="products", period=DAY, **kw):
    return sample.manager.get_ifind_research_context(CODE, section, period=period, **kw)


@pytest.mark.parametrize("section", ["holders", "products"])
def test_cold_hot_refresh_and_period(sample, section):
    n = 10 if section == "holders" else 1
    start = monotonic()
    with ResearchRun(60).bind(), ordinary_financial_scope():
        first = read(sample, section)
        assert first["items"] and not first["errors"]
        assert len(sample.calls) == n and sample.calls[0][3] > start+10
        assert read(sample, section) == first and len(sample.calls) == n
        marker = financial_refresh.set((CODE, "force"))
        try:
            assert read(sample, section) == read(sample, section) == first
            assert len(sample.calls) == 2*n
        finally:
            financial_refresh.reset(marker)
        prev = read(sample, section, "2024-12-31")
        assert len(sample.calls) == 3*n
        if section == "holders":
            a, b = [IfindShareholders.model_validate_json(json.dumps(v)) for v in (first, prev)]
            assert a.items[0].name == b.items[-1].name
            assert shareholder_concentration_change(a, b)[0] == Decimal(0)
            with pytest.raises(ValueError):
                shareholder_concentration_change(a, b.model_copy(update={"security": "000001.SZ"}))
        else:
            assert first["items"][0]["name"] != prev["items"][0]["name"]
            assert first["items"][0]["revenue"]["currency"] == "CNY"


@pytest.mark.parametrize("section", ["holders", "products"])
@pytest.mark.parametrize("case", ["wrong_security", "multiple_tables", "wrong_period", "late", "timeout", "cancel"])
def test_refuse_bad_batch(sample, section, case):
    def mutate(p, data, rank):
        if case == "wrong_security":
            p["tables"][0]["thscode"] = "300260.SZ"
        elif case == "multiple_tables":
            p["tables"].append(p["tables"][0])
        elif case == "wrong_period":
            p["inputParams"]["params"][1]["params"][0]["value"] = "20241231"
        elif case == "late":
            data[detail._DISCLOSED] = ["20261110"]
        elif case == "timeout":
            raise TimeoutError()
        else:
            run.stop("cancelled")

    sample.mutate = mutate
    run = ResearchRun(60)
    with run.bind():
        if case == "cancel":
            with pytest.raises(ResearchStopped):
                read(sample, section)
        else:
            result = read(sample, section)
            assert not result["items"] and result["errors"]
    assert len(sample.calls) == 1


@pytest.mark.parametrize("case", ["duplicates", "float", "ratio", "total", "rank"])
def test_top_ten_invalid(sample, case):
    def mutate(p, data, rank):
        if case == "duplicates":
            data[detail._HOLDERS[0]] = ["同名"]
        if case == "float":
            data["ths_top10_float_hlolder_held_ratio_stock"] = data.pop(detail._TOP_TEN)
        if case == "ratio":
            data[detail._HOLDERS[2]] = [45]
        if case == "total":
            data[detail._TOP_TEN] = [5]
        if case == "rank":
            p["inputParams"]["params"][1]["params"][1]["value"] = "11"

    sample.mutate = mutate
    out = read(sample, "holders")
    assert out["errors"] and not out["items"]


@pytest.mark.parametrize("case", ["shift", "cost", "margin", "empty"])
def test_product_pairing(sample, case):
    def mutate(p, data, rank):
        if case == "shift":
            data[detail._PRODUCTS["revenue"]] = ["100;;200"]
        if case == "cost":
            data[detail._COST] = [169]
        if case == "margin":
            data[detail._PRODUCTS["gross_margin"]] = ["--;50"]
        if case == "empty":
            for k in detail._PRODUCTS.values():
                data[k] = [""]
    sample.mutate = mutate
    out = read(sample)
    if case == "empty":
        assert out["no_data_periods"] == [DAY] and not out["items"]
    else:
        assert out["errors"]
        if case == "shift":
            assert not out["items"]
        else:
            assert out["items"][0]["revenue"]["value"] == 100
            assert out["items"][0]["gross_margin"] is None
            if case == "margin":
                assert out["items"][1]["gross_margin"]["value"] == 50


def test_business_fills_products_without_implicit_holder_requests(sample, monkeypatch):
    monkeypatch.setattr(data_tools, "_get_fetcher_manager", lambda: sample.manager)
    monkeypatch.setattr(explore_agents, "_run_explore", lambda *a, **k: {"ok": False, "error": "offline"})
    with ResearchRun(60).bind():
        out = explore_agents.run_business_agent(CODE, "贵州茅台", None, research={})
    assert out["data"]["product_segments"]["items"][1]["name"] == "乙"
    assert [c[0] for c in sample.calls] == ["products"]


def test_expired_and_invalid_identity(sample):
    with pytest.raises(ValueError):
        read(sample, "bad")
    assert read(sample, deadline=monotonic()-1)["errors"]
    assert sample.manager.get_ifind_research_context("000001.SH", "holders")["errors"]
    assert not sample.calls


def test_choice_aggregation_uses_http_in_authorized_scope_only(sample, monkeypatch):
    from tests.test_ifind_http_financial_manager import _install_choice_native, _stub_capital_chain, _freeze_calendar
    _install_choice_native(monkeypatch, "600519.SH")
    _stub_capital_chain(monkeypatch)
    _freeze_calendar(monkeypatch)
    baseline = sample.cfg.financial_cache_contract
    with ordinary_financial_scope():
        assert sample.cfg.financial_cache_contract != baseline
        result = sample.manager.get_fundamental_context(CODE, budget_seconds=30)
    detail_block = result["research"]
    assert len(detail_block["product_segments"]["items"]) == 2
    assert detail_block["shareholder_details"]["coverage"] == "complete"
    assert len(sample.calls) == 11 and {c[1] for c in sample.calls} == {"20260930"}
    sample.manager.get_fundamental_context(CODE, budget_seconds=30)
    assert len(sample.calls) == 11


@pytest.mark.parametrize("field,value", [(detail._DISCLOSED, "202641"), (detail._PRODUCTS["name"], 123)])
def test_no_fabricated_name_or_date(sample, field, value):
    sample.mutate = lambda p, data, rank: data.update({field: [value]})
    assert read(sample)["errors"]


def test_prior_income_retained_and_partial_not_cached(sample, monkeypatch, tmp_path):
    from data_provider.base import _ifind_research_omissions
    from src.deep_research_dims import dim_cache
    from src.services.deep_research_service import _cacheable_report

    monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path))

    def partial(p, data, rank):
        if sample.calls[-1][1] == "20260930":
            for field in detail._PRODUCTS.values():
                data[field] = [""]
        else:
            data[detail._DISCLOSED] = ["20260831"]
            data[detail._COST] = [180]
    sample.mutate = partial
    with ResearchRun(60).bind():
        r = _ifind_research_omissions(CODE, {}, monotonic()+20, sample.cfg, include_holders=False,
                                       deep_identity=True, report_date="2026-09-30")
        prior = r["product_segments"]
        assert prior["earlier_period_reference"] and prior["no_data_periods"] == ["2026-09-30"]
        assert prior["errors"] == ["prior:cost_unconfirmed"]
        assert prior["items"][0]["revenue"]["value"] == 100 and prior["items"][0]["cost"] is None
        assert [call[1] for call in sample.calls] == ["20260930", "20260630"]
        business = {"status": "ok", "product_segments": prior}
        assert not _cacheable_report({"status": "success", "dimensions": {"business": business}})
        dim_cache.save_cached_dim(CODE, "business", business)
        assert not list(tmp_path.rglob("*.json"))


def test_short_waiter_cannot_abort_owner(sample):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    from threading import Event

    entered, release = Event(), Event()

    def pause(*args):
        entered.set()
        assert release.wait(3)

    sample.mutate = pause
    with ResearchRun(30).bind(), ThreadPoolExecutor(max_workers=1) as pool:
        owner = pool.submit(copy_context().run, read, sample)
        try:
            assert entered.wait(2)
            assert read(sample, deadline=monotonic()+0.02)["errors"] == ["ifind:timeout"]
        finally:
            release.set()
        assert owner.result()["items"] and len(sample.calls) == 1


def test_details_dont_consume_financial_verification_budget(sample, monkeypatch):
    from tests.test_ifind_http_financial_manager import (
        _install_choice_native, _stub_capital_chain, _freeze_calendar, _install_fake_clock, _http_payload, Q3,
    )

    _install_choice_native(monkeypatch, "600519.SH")
    _stub_capital_chain(monkeypatch)
    _freeze_calendar(monkeypatch)
    clock = _install_fake_clock(monkeypatch, start=monotonic())
    monkeypatch.setattr(detail, "monotonic", http.monotonic)
    sample.cfg.ifind_http_financial_first = True
    original = http._http_api_curl_post
    end = clock["now"] + 30
    remaining = []

    def dispatch(url, headers, body, *, label):
        if label == "finance":
            remaining.append(end-clock["now"])
            return 200, _http_payload(Q3, "600519.SH", "20261031")
        response = original(url, headers, body, label=label)
        if label == "holders" and sample.calls[-1][2] == 2:
            clock["now"] = request_deadline.get()
        return response

    monkeypatch.setattr(http, "_http_api_curl_post", dispatch)
    with ordinary_financial_scope():
        result = sample.manager.get_fundamental_context(CODE, budget_seconds=30)
    assert remaining == [15] and result["growth"]["data"]["revenue"] == Q3["revenue"]
    assert "ifind:holders:timeout" in str(result["errors"])


def test_only_empty_column_keeps_proven_income(sample):
    sample.mutate = lambda p, data, rank: data.update({detail._PRODUCTS["cost"]: [None]})
    result = read(sample)
    assert result["errors"] == ["cost_unconfirmed"]
    assert [item["revenue"]["value"] for item in result["items"]] == [100, 200]
    assert all(item["cost"] is None and item["gross_profit"] is None for item in result["items"])


@pytest.mark.parametrize("case", ["unit", "table_unit", "fractional_capital", "overflow", "aggregate"])
def test_holders_units_and_exact_share_total(sample, case):
    def mutate(payload, table, rank):
        if case in {"unit", "table_unit"}:
            (payload if case == "unit" else payload["tables"][0])["unit"] = "万股"
        elif case == "fractional_capital":
            table[detail._CAPITAL] = [10000.1]
        elif case == "overflow":
            table[detail._CAPITAL] = [100000]
            table[detail._HOLDERS[1]] = [10001]
            table[detail._HOLDERS[2]] = [10]
            table[detail._TOP_TEN] = [100]
        else:
            table[detail._TOP_TEN] = [9.59]

    sample.mutate = mutate
    result = read(sample, "holders")
    assert not result["items"] and result["errors"]
