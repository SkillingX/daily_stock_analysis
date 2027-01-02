"""同一分钟并发生成与历史关联回归，使用真实文件和 SQLite，仅替换模型。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

import pytest

from src.services import supply_chain_report_service as svc
from src.services.history_service import HistoryService
from src.storage import AnalysisHistory, DatabaseManager


@pytest.fixture
def archive(tmp_path, monkeypatch):
    DatabaseManager.reset_instance()
    db = DatabaseManager(db_url=f"sqlite:///{tmp_path}/history.db")
    monkeypatch.setattr(svc, "get_db", lambda: db)
    monkeypatch.setattr(svc, "_SUPPLY_CHAIN_DIR", tmp_path)
    yield db
    db._engine.dispose()
    DatabaseManager.reset_instance()


def test_same_minute_reports_keep_separate_sessions_files_and_rows(archive, monkeypatch):
    codes = ["300209.SZ", "688183.SH", "688046.SH", "300857.SZ", "300623.SZ"]
    barrier = Barrier(len(codes), timeout=12)
    sessions = {}

    def chat(message, session_id, progress_callback, context):
        code = next(code for code in codes if code in message)
        assert context == {"stock_code": code[:6], "stock_name": code}
        sessions[code] = session_id
        barrier.wait()
        return SimpleNamespace(success=True, content=f"# {code}")

    monkeypatch.setattr(svc, "_get_executor", lambda: SimpleNamespace(chat=chat))
    monkeypatch.setattr(svc, "datetime", SimpleNamespace(now=lambda: datetime(2027, 1, 2, 12, 7)))
    service = svc.SupplyChainReportService()
    with ThreadPoolExecutor(max_workers=len(codes)) as pool:
        tasks = {code: pool.submit(service.generate_report_async, code, code, f"task-{code}") for code in codes}
    assert len(set(sessions.values())) == len(codes)
    for code, future in tasks.items():
        result = future.result()
        rid = result["report_id"]
        assert rid.startswith("sc_202701021207_") and sessions[code] == f"supply_chain_report:{rid}"
        report = archive.get_supply_chain_report(rid)
        assert report.analysis_trace_id == f"task-{code}"
        assert report.stock_code == code[:6]
        assert Path(report.md_path).read_text() == f"# {code}"
        assert service.get_report(rid)["markdown"] == f"# {code}"
    assert archive.get_supply_chain_reports()[1] == 5


def test_backfill_and_legacy_links(archive, tmp_path, monkeypatch):
    path = tmp_path / "sc_202701021207_1.md"
    path.write_text("# 300209")
    assert archive.save_supply_chain_report(path.stem, "topic", None, str(path), "success",
                                            stock_code="300209", analysis_trace_id="owner")
    link = dict(report_id=path.stem, report_url=str(path), report_status="ready",
                data_sources=["local", "serenity"], company_position="summary")
    payload = json.dumps(link)
    with archive.get_session() as session:
        for code, trace in [("300209.SZ", "owner"), ("300623.SZ", "other"), ("300209", "cached")]:
            session.add(AnalysisHistory(code=code, name="fixture", query_id=trace, supply_chain=payload, context_snapshot="{}",
                                        raw_result=json.dumps({"supply_chain": link})))
        session.commit()
    history = HistoryService(archive)
    for trace in ["owner", "other", "cached"]:
        row = archive.get_latest_analysis_by_query_id(trace)
        assert archive.update_analysis_history_supply_chain(row.id, payload) == (trace == "owner")
        detail = history.get_history_detail_by_id(row.id)
        from api.v1.endpoints.analysis import get_analysis_status
        task = get_analysis_status(trace).model_dump()["result"]["report"]
        for data in [detail["supply_chain"], detail["raw_result"]["supply_chain"],
                     json.loads(task["supply_chain"]), task["details"]["raw_result"]["supply_chain"]]:
            if trace != "other":
                assert data == link
            else:
                assert data == dict(company_position="summary", report_status="unavailable", data_sources=["local"])
        assert archive.get_analysis_history_by_id(row.id).supply_chain == payload

    from sqlalchemy.exc import OperationalError

    def broken_query(rid):
        raise OperationalError("query", {}, RuntimeError("unavailable"))

    with monkeypatch.context() as patch:
        patch.setattr(archive, "get_supply_chain_report", broken_query)
        owner = archive.get_latest_analysis_by_query_id("owner")
        assert history.get_history_detail_by_id(owner.id)["supply_chain"]["company_position"] == "summary"
        task = get_analysis_status("owner").model_dump()["result"]["report"]
        assert json.loads(task["supply_chain"])["report_status"] == "unavailable"

    path.unlink()
    assert archive.get_latest_supply_chain_report_by_stock("300209") is None
    owner = archive.get_latest_analysis_by_query_id("owner")
    assert not archive.update_analysis_history_supply_chain(owner.id, payload)
    assert history.get_history_detail_by_id(owner.id)["supply_chain"]["report_status"] == "unavailable"


def test_bound_stock_used_for_direct_enrichment(archive, monkeypatch):
    from src.agent import runner, supply_chain_executor as executor
    from src.agent.factory import build_supply_chain_executor
    from src.config import get_config

    monkeypatch.setattr(runner, "run_agent_loop", lambda **kw: runner.RunLoopResult(
        success=True, content="# 300209", total_steps=1, tool_calls_log=[
            {"success": True, "arguments": {"ticker": "600519"}, "result_str": '{"product_matrix":[]}'},
            {"success": True, "arguments": {"ticker": "300209.SZ"},
             "result_str": '{"stock_code":"600519","product_matrix":[]}'},
        ]))

    def execute(self, tool, **kwargs):
        assert kwargs["ticker"] == "300209" and kwargs["company"] == "行云科技"
        if tool == "analyze_product_matrix":
            return {"products": [{"name": "样本", "category": "core"}]}
        return {}

    monkeypatch.setattr(executor, "_capacity_inputs", lambda *a: {})
    monkeypatch.setattr(executor.ToolRegistry, "execute", execute)
    monkeypatch.setattr(svc, "_get_executor", lambda: build_supply_chain_executor(get_config()))
    result = svc.SupplyChainReportService().generate_report_async("300209.SZ", "行云科技", "trace")
    obj = json.loads(archive.get_supply_chain_report(result["report_id"]).deep_dive_json)["deep_dive_obj"]
    assert obj["product_matrix"][0]["name"] == "样本"
    assert (obj["ticker"], obj["company"]) == ("300209", "行云科技")


def test_baostock_wrong_stock_and_timeout(monkeypatch):
    from data_provider.baostock_fetcher import BaostockFetcher, _FINANCIAL_CACHE
    from unittest.mock import Mock
    from data_provider import akshare_fetcher

    sdk = Mock()
    sdk.login.return_value.error_code = sdk.logout.return_value.error_code = "0"
    monkeypatch.setattr(BaostockFetcher, "_get_baostock", lambda self: sdk)
    other = BaostockFetcher()
    rs = sdk.query_profit_data.return_value
    rs.error_code, rs.fields = "0", ["code", "statDate", "roeAvg"]
    rs.next.side_effect = [True, False]
    rs.get_row_data.return_value = ["sh.600519", "2025-12-31", "0.2"]
    monkeypatch.delitem(_FINANCIAL_CACHE, ("300209", "2025", "2025"), raising=False)
    dispatch = Mock(side_effect=lambda fn, *args, **kw: fn(*args))
    monkeypatch.setattr(akshare_fetcher, "_akshare_call_with_timeout", dispatch)
    assert other.get_financial_data("300209", "2025", "2025") is None
    sdk.query_operation_data.assert_not_called()
    assert ("300209", "2025", "2025") not in _FINANCIAL_CACHE
    sdk.logout.assert_called_once()
    dispatch.side_effect = TimeoutError()
    assert other.get_financial_data("300209", "2025", "2025") is None
    assert dispatch.call_count == 2

def test_manual_label_does_not_make_a_topic_report_stock_evidence(archive, monkeypatch):
    def chat(**kwargs):
        assert kwargs["context"] is None
        return SimpleNamespace(success=True, content="主题研究")

    monkeypatch.setattr(svc, "_get_executor", lambda: SimpleNamespace(chat=chat))
    service = svc.SupplyChainReportService()
    report = service.generate_report("白酒行业比较", raw_code="600519")
    assert report["archived"]
    assert service.get_report(report["report_id"])["stock_code"] == "600519"
    assert service.get_latest_by_stock_code("600519") is None


def test_v3_reuses_log_and_preserves_decimal_json(monkeypatch):
    from src.agent.supply_chain_executor import _call_v3_tools_directly
    from src.schemas.supply_chain import SupplyChainDeepDiveV3

    calls = []
    payloads = {
        "analyze_product_matrix": {"products": [{"name": "A", "category": "core"}]},
        "analyze_market_position": {"positions": []},
        "extract_key_partners": {"customers": [], "suppliers": []},
        "analyze_industry_outlook": {"outlooks": []},
        "analyze_financial_quality": {"reports": []},
        "analyze_capacity_outlook": {"capacity_outlook": {
            "ticker": "300209", "company": "行云科技",
            "forecasts": [{"time_window": "near_term_3_6m", "period_label": "Q2",
                           "predicted_utilization_pct": 89.25, "inference_basis": "test"}],
        }},
    }

    def execute(name, **kwargs):
        calls.append(name)
        return payloads[name]

    log = [{"success": True, "tool": tool, "arguments": {"ticker": "300209.SZ"},
            "result": json.dumps({"ticker": "300209", **result})} for tool, result in payloads.items()]
    log[1]["result_str"] = log[1].pop("result")
    registry = SimpleNamespace(execute=execute)
    data = _call_v3_tools_directly(registry, "300209", "行云科技", log)
    assert calls == []
    assert data["sections_executed"] == ["product_matrix", "capacity_outlook"]
    assert "market_position" in data["sections_skipped"]
    stored = svc.SupplyChainReportService._validate_deep_dive_payload(data)
    assert stored["capacity_outlook"]["forecasts"][0]["predicted_utilization_pct"] == "89.25"
    assert SupplyChainDeepDiveV3.model_validate_json(json.dumps(stored)).ticker == "300209"
    from src.agent.tools.supply_chain_tools import _build_fallback_capacity_outlook

    empty = {**log[-1], "result": json.dumps(_build_fallback_capacity_outlook("300209", "行云科技", ""))}
    for sequence in ([*log, empty], [empty, *log]):
        merged = _call_v3_tools_directly(registry, "300209", "行云科技", sequence)
        assert merged["capacity_outlook"] == data["capacity_outlook"]
    assert calls == []
    # 异股和损坏数据只补相应章节，无效补取不影响有效章节。
    log[0]["arguments"] = {"ticker": "600519"}
    log[1]["result_str"] = '{"positions":[{"bad":true}]}'
    payloads["analyze_market_position"] = {"positions": [{}]}
    log[-1]["result"] = json.dumps({"capacity_outlook": {"ticker": "600519", "company": "异股"}})
    monkeypatch.setattr("src.agent.supply_chain_executor._capacity_inputs", lambda *a: {})
    data = _call_v3_tools_directly(registry, "300209", "行云科技", log)
    assert calls == ["analyze_product_matrix", "analyze_market_position", "analyze_capacity_outlook"]
    assert data["sections_executed"] == ["product_matrix", "capacity_outlook"]


def test_topic_identity_and_partial_tool_reuse():
    from src.agent.supply_chain_executor import _extract_ticker_company, _call_v3_tools_directly

    hint = "关注 600519"
    message = svc.build_supply_chain_user_message
    assert _extract_ticker_company(message("贵州茅台 600519", None)) == ("600519", "贵州茅台")
    assert _extract_ticker_company(message("行业", hint)) == ("", "")
    assert _extract_ticker_company(message("300209 与 600519", None)) == ("", "")
    assert _extract_ticker_company(message("行云科技 300209", hint))[0] == "300209"
    data = _call_v3_tools_directly(None, "300209", "行云科技", [
        {"success": True, "tool": "analyze_financial_quality", "result": '{"reports":[{"period":"2025"}]}'},
    ])
    assert data["sections_executed"] == ["financial_quality"]


def test_exchange_conflict_and_dates_do_not_become_stocks(archive):
    from src.agent.runner import matches_report_stock
    from src.agent.supply_chain_executor import _extract_ticker_company as parse

    assert parse("上证指数 000001.SH") == ("", "")
    assert parse("000001.SH / 000001.SZ") == ("", "")
    assert parse("202612 行业月报") == ("", "")
    assert parse("202612 生益电子 688183")[0] == "688183"
    assert not matches_report_stock({"ticker": "000001.SH"}, "000001.SZ")
    assert matches_report_stock({"ticker": "SZ000001"}, "000001.SZ")
    assert svc.SupplyChainReportService._normalize_stock_code("000001.SH") is None
    assert archive.get_latest_supply_chain_report_by_stock("000001.SH") is None


@pytest.mark.parametrize("kind,expected", [
    ("success", 1), ("partial", 2), ("failed", 2), ("wrong_stock", 2), ("empty", 2), ("invalid", 2),
    ("other_tool", 3),
])
def test_same_batch_and_next_step_preserve_every_tool_reply(kind, expected):
    from unittest.mock import Mock
    from src.agent.runner import run_agent_loop, ToolCall
    from src.agent.llm_adapter import LLMResponse
    from src.agent.supply_chain_executor import _V3_FIELDS, _can_reuse_v3

    def execute(name, **kwargs):
        if kind == "failed":
            return {"error": "transient"}
        if kind == "invalid":
            return {"products": [{}]}
        return {"ticker": "600519" if kind == "wrong_stock" else "300209",
                "status": "partial" if kind == "partial" else "ok",
                "products": [] if kind == "empty" else [{"name": "A", "category": "core"}]}

    def call(i, **kwargs):
        args = {"company": "行云科技", "ticker": "300209", **kwargs}
        return ToolCall(id=str(i), name="other" if kind == "other_tool" else "analyze_product_matrix",
                        arguments=dict(reversed(list(args.items()))) if i == 2 else args)

    registry = Mock()
    registry.execute.side_effect = execute
    events = []
    previous = []
    for _ in range(2):
        registry.reset_mock()
        llm = Mock()
        llm.call_with_tools.side_effect = [
            LLMResponse(tool_calls=[call(1), call(2)]),
            LLMResponse(tool_calls=[call(3), call(4, top_k=2)]),
            LLMResponse(content="ok"),
        ]
        messages = [{"role": "user", "content": "test"}]
        events.clear()
        result = run_agent_loop(messages=messages, tool_registry=registry, llm_adapter=llm,
                                reusable_reads=dict.fromkeys(_V3_FIELDS, _can_reuse_v3),
                                progress_callback=events.append)
        assert result.success and registry.execute.call_count == expected + 1
        assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ["1", "2", "3", "4"]
        for stage in ("tool_start", "tool_done"):
            assert sorted(e["call_id"] for e in events if e["type"] == stage) == ["1", "2", "3", "4"]
        assert sum(e["cached"] for e in result.tool_calls_log) == 3 - expected
        if kind == "success":
            keys = [e["argument_fingerprint"] for e in result.tool_calls_log]
            assert len(set(keys)) == 2
            if _:
                assert not set(keys).intersection(previous)
            previous = keys


def test_capacity_placeholder_is_not_a_reusable_success():
    from src.agent.supply_chain_executor import _can_reuse_v3
    from src.agent.tools.supply_chain_tools import _build_fallback_capacity_outlook

    args = {"ticker": "300209", "company": "行云科技"}
    fallback = _build_fallback_capacity_outlook("300209", "行云科技", "")
    assert not _can_reuse_v3("analyze_capacity_outlook", args, json.dumps(fallback))


@pytest.mark.parametrize("latency", [50, 49.8])
def test_scheduled_agent_reserves_final_answer_after_repeated_variants(archive, monkeypatch, latency):
    from src.agent import runner, supply_chain_executor as executor
    from src.agent.llm_adapter import LLMResponse, ToolCall
    from src.agent.tools.registry import ToolDefinition, ToolRegistry

    clock = [1000.0]
    calls = []
    monkeypatch.setattr(executor, "monotonic", lambda: clock[0])
    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    registry = ToolRegistry()

    def read(**kwargs):
        clock[0] += latency
        return {"products": [{"name": "A", "category": "core"}]}

    registry.register(ToolDefinition("analyze_product_matrix", "fixture", [], read))

    def answer(messages, tools, timeout):
        calls.append((bool(tools), timeout))
        if not tools:
            assert "不再调用工具" in messages[-1]["content"]
            return LLMResponse(content="行云科技 300209 正文", provider="fixture")
        clock[0] += 10
        return LLMResponse(provider="fixture", tool_calls=[
            ToolCall(str(len(calls)), "analyze_product_matrix",
                     {"ticker": "300209", "company": "行云科技", "top_k": len(calls)})
        ])

    loop = executor.SupplyChainExecutor(registry, SimpleNamespace(call_with_tools=answer))
    monkeypatch.setattr(svc, "_get_executor", lambda: loop)
    monkeypatch.setattr(executor, "_capacity_inputs", lambda *a: pytest.fail("must not supplement after deadline"))
    out = svc.SupplyChainReportService().generate_report_async("300209.SZ", "行云科技", "scheduled")
    assert out["status"] == "success" and len(calls) == 18
    assert calls[0] == (True, 1020) and calls[-1] == (False, pytest.approx(1200 - 17 * (latency + 10)))
    assert archive.get_supply_chain_report(out["report_id"]).stock_code == "300209"


def test_v3_direct_checks_deadline_before_each_tool_and_after_capacity(monkeypatch):
    from src.agent import supply_chain_executor as executor
    from src.patches.eastmoney_patch import request_deadline

    clock = [10.0]
    calls = []
    monkeypatch.setattr(executor, "monotonic", lambda: clock[0])

    def execute(tool, **kwargs):
        calls.append(tool)
        clock[0] += 1
        return {"products": [{"name": "A", "category": "core"}]}

    def capacity(*args):
        clock[0] += 1
        return {}

    monkeypatch.setattr(executor, "_capacity_inputs", capacity)
    for duration in (1, 6):
        calls.clear()
        token = request_deadline.set(clock[0] + duration + 8)
        try:
            part = executor._call_v3_tools_directly(SimpleNamespace(execute=execute), "300209", "行云科技", [])
        finally:
            request_deadline.reset(token)
        assert part["product_matrix"] and len(calls) == min(duration, 5)
        assert "analyze_capacity_outlook" not in calls


@pytest.mark.parametrize("finish", ["length", "content_filter", "tool_calls"])
def test_failed_final_answer_preserves_usage_and_prior_tools(finish):
    from time import monotonic

    from src.agent.llm_adapter import LLMResponse, ToolCall
    from src.agent.runner import run_agent_loop
    from src.agent.tools.registry import ToolDefinition, ToolRegistry

    registry = ToolRegistry()
    executed = []
    registry.register(ToolDefinition("read", "fixture", [], lambda: executed.append(1) or {"value": 1}))

    def answer(messages, tools, timeout):
        return LLMResponse(
            provider="fixture", usage={"total_tokens": 10 if tools else 13},
            finish_reason="tool_calls" if tools else finish,
            tool_calls=[ToolCall("read-1" if tools else "read-2", "read", {})]
            if tools or finish == "tool_calls" else [],
        )

    result = run_agent_loop(messages=[{"role": "user", "content": "test"}], tool_registry=registry,
                            llm_adapter=SimpleNamespace(call_with_tools=answer), max_steps=2,
                            research_deadline=monotonic() + 180)
    assert not result.success and result.total_tokens == 23 and result.provider == "fixture"
    assert result.models_used == ["fixture", "fixture"]
    assert executed == [1] and len(result.tool_calls_log) == 1
