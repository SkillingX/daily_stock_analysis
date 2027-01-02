"""Report-level usage attribution: generation, save, day cache, history read.

Issue #55 acceptance: the per-run ledger reaches the saved report and the SSE
done event; a day-cache hit or history read keeps the generating run's usage
without any new outbound or duplicated accounting.
"""

from __future__ import annotations

import concurrent.futures
import json
import time
from pathlib import Path
from typing import Any, Callable, Iterator
from uuid import uuid4

import httpx
import pytest

from tests.test_choice_integration import choice_transport  # noqa: F401 - fixture injection
from tests.test_model_attempt_ledger import usage_provider  # noqa: F401 - fixture injection
from tests.test_model_concurrency import provider  # noqa: F401 - fixture injection


@pytest.fixture
def report_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, choice_transport: Any, provider: tuple[str, dict[str, Any]]) -> Iterator[tuple[str, dict[str, Any], Path]]:
    from src.agent.deep_research import orchestrator
    from src.deep_research_dims.context import SharedContext, _safe_fundamental
    from src.services import deep_research_service as service
    from src.storage import DatabaseManager
    from api.v1.endpoints.deep_research import router

    base, observed = provider
    observed["research_mode"] = 2
    cfg = choice_transport
    cfg.deep_research_engine = "dual_track"
    observed["legacy_text"] = 0
    cfg.deep_research_timeout_seconds = 30
    cfg.litellm_model = cfg.agent_litellm_model = "openai/fixture"
    cfg.llm_model_list = [{"model_name": "openai/fixture", "litellm_params": {"model": "openai/fixture", "api_base": base, "api_key": "fixture-key"}}]
    cfg.llm_temperature = 0.3
    monkeypatch.setattr(cfg, "is_agent_available", lambda: True)
    monkeypatch.setattr(service, "_dual_track_adapter", None)
    monkeypatch.setattr(service, "_executor_instance", None)
    monkeypatch.setattr(service, "_DEEP_RESEARCH_DIR", tmp_path / "reports")
    monkeypatch.setattr(service, "_report_cache", {})
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    database = DatabaseManager(f"sqlite:///{tmp_path / 'reports.sqlite'}")
    monkeypatch.setattr(service, "get_db", lambda: database)
    context = SharedContext("600519", "样本", "2026-10-15", quote={"price": 50.0})
    context.fundamental = _safe_fundamental("600519", context)
    monkeypatch.setattr(orchestrator, "build_shared_context", lambda *args, **kwargs: context)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    from fastapi import FastAPI
    import socket
    import threading
    import uvicorn

    app = FastAPI()
    app.include_router(router)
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
        yield f"http://127.0.0.1:{port}", observed, tmp_path / "reports"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        listener.close()
        database._engine.dispose()


def request_body(run_id: str, code: str = "600519", force_refresh: bool = True, dims: list[str] | None = None) -> dict[str, Any]:
    return {"stock_code": code, "stock_name": "样本",
            "dims": dims or ["fundamental", "intel"],
            "force_refresh": force_refresh, "run_id": run_id}


def wait_until(predicate: Any) -> None:
    deadline = time.monotonic() + 30
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.05)


def _events(response_text: str) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in response_text.splitlines() if line.startswith("data: ")]


def _run_generate_and_read(base: str, reports_dir: Path, run_id: str,
                           dims: list[str]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], float]:
    """两 pilot 用例共用的入口块：真实 SSE 消费 + 落盘 dims 读取 + 历史详情读取。

    返回 ``(done, payload, detail, wall_seconds)``——``wall_seconds`` 是从
    HTTP 入口到响应完成的同一单调时钟时长（报告级时延；与账本出站起点
    不同口径，不得与模型占用相减混比）。"""
    with httpx.Client(base_url=base, timeout=90, trust_env=False) as client:
        started = time.monotonic()
        response = client.post("/generate/stream", json=request_body(run_id, dims=dims))
        wall_seconds = time.monotonic() - started
        assert response.status_code == 200, response.text[:300]
        done = next(e for e in _events(response.text) if e["type"] == "done")
        assert done.get("run_id") == run_id, done.get("run_id")  # 终态身份与请求一致
        payload = json.loads((reports_dir / f"{done['report_id']}_dims.json").read_text(encoding="utf-8"))
        detail = client.get(f"/reports/{done['report_id']}").json()["data"]
    return done, payload, detail, wall_seconds


def _record_pilot_evidence(
    record_property: Callable[[str, Any], None], usage: dict[str, Any], wall_seconds: float,
) -> None:
    """issue #161 轻量验收证据（JUnit record_property，pytest -q 即可复跑）。

    ``first_visible_delta_seconds`` 如实 unknown：首个有效块只能在同一
    SDK/适配器边界、同一时钟的两点直接相减观测（见 docs A5 计量第 5 条），
    公开报告入口/SSE 不逐模型发增量，报告页时间不替代首块时延。"""
    record_property("outbound", usage["outbound"])
    record_property("model_wait_seconds", usage["model_wait_seconds"])
    record_property("model_exec_seconds", usage["model_exec_seconds"])
    record_property("local_report_post_seconds", round(wall_seconds, 4))
    record_property("usage_completeness", usage["completeness"])
    record_property("first_visible_delta_seconds", "unknown")


def test_generation_saves_usage_metadata_and_history_reads_it(report_http: tuple[str, dict[str, Any], Path]) -> None:
    """done 事件与落盘产物携带同一份生成用量，历史读取引用原归属。"""
    base, observed, reports_dir = report_http
    run_id = uuid4().hex
    with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
        response = client.post("/generate/stream", json=request_body(run_id))
        events = _events(response.text)
        done = next(event for event in events if event["type"] == "done")
        assert done["status"] in {"success", "partial"}, done
        usage = done["model_usage"]
        assert usage["origin_run_id"] == run_id
        assert usage["outbound"] >= 1
        assert observed["count"] == usage["outbound"]  # ledger equals real requests
        # Known usage here is 2 tokens per provider call; only known values counted.
        assert usage["known"]["total_tokens"] == 2 * usage["outbound"]
        assert usage["completeness"] == "complete"

        report_id = done["report_id"]
        dims_path = reports_dir / f"{report_id}_dims.json"
        payload = json.loads(dims_path.read_text(encoding="utf-8"))
        assert payload["model_usage"] == usage
        assert payload["run_id"] == run_id
        # Per-attempt sidecar detail survives save: attribution, terminal
        # state, and the audit-row link are traceable after history reads.
        attempts = payload["model_usage"]["attempt_records"]
        assert attempts and all(a["run_id"] == run_id for a in attempts)
        outbound_attempts = [a for a in attempts if a["outbound"]]
        assert outbound_attempts
        assert all(a["usage_record_id"] is not None for a in outbound_attempts
                   if a["usage_presence"] == "provided")
        audit_total = len([a for a in attempts if a["usage_record_id"] is not None])
        # Every outbound of this fixture reports usage, so audit rows equal
        # real outbounds exactly, each with its own row id.
        assert audit_total == usage["outbound"]
        assert len({a["usage_record_id"] for a in attempts if a["usage_record_id"] is not None}) == audit_total

        detail = client.get(f"/reports/{report_id}").json()["data"]
        assert detail["model_usage"] == usage
        assert detail["run_id"] == run_id


def test_day_cache_hit_keeps_origin_usage_without_new_outbound(report_http: tuple[str, dict[str, Any], Path]) -> None:
    """第二次请求命中日缓存：done 引用原生成的 run 与用量，零新增出站。"""
    base, observed, reports_dir = report_http
    first_run = uuid4().hex
    with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
        first = client.post("/generate/stream", json=request_body(first_run))
        first_done = next(e for e in _events(first.text) if e["type"] == "done")
        assert first_done["status"] in {"success", "partial"}, first_done
        first_outbound = observed["count"]
        first_report_id = first_done["report_id"]

        cached_run = uuid4().hex
        second = client.post("/generate/stream", json=request_body(cached_run, force_refresh=False))
        second_events = _events(second.text)
        second_done = next(e for e in second_events if e["type"] == "done")
        assert second_done.get("cache_hit") is True

        # The first (cacheable) generation must include real model outbounds.
        assert first_outbound > 0
        assert first_done["model_usage"]["outbound"] == first_outbound
        # No new model outbound and no copied accounting: the read keeps the
        # generating run's usage and report identity.
        assert observed["count"] == first_outbound
        cached_usage = second_done["model_usage"]
        assert cached_usage["origin_run_id"] == first_run
        assert cached_usage["origin_report_id"] is None or cached_usage["origin_report_id"] == first_report_id
        assert cached_usage["outbound"] == first_done["model_usage"]["outbound"]

        detail = client.get(f"/reports/{second_done['report_id']}").json()["data"]
        assert detail["model_usage"]["origin_run_id"] == first_run


def test_cancel_after_partial_ready_keeps_late_usage_consistent(report_http: tuple[str, dict[str, Any], Path]) -> None:
    """Cancel while the streamed response headers are still being held: the
    call went out and stays attributed as cancelled in-flight, the run may
    finish with a direct done (the promptly interrupted call leaves nothing
    worth a partial snapshot), usage stays honestly unknown because no
    stream data ever arrived, Agent rows record unknown usage, and the
    saved artifacts and history reads agree without any extra outbound."""
    base, observed, reports_dir = report_http
    observed["hold_seconds"] = 3.0
    observed["hold_models"] = True
    run_id = uuid4().hex
    try:
        with httpx.Client(base_url=base, timeout=90, trust_env=False) as client, concurrent.futures.ThreadPoolExecutor() as pool:
            generating = pool.submit(client.post, "/generate/stream", json=request_body(run_id))
            wait_until(lambda: observed["active"] > 0)
            server_seen = observed["count"]
            assert client.post(f"/runs/{run_id}/cancel").status_code == 200
            response = generating.result(timeout=90)
            events = _events(response.text)
            # A prompt cancellation can finish the run with a direct done:
            # the interrupted stream leaves nothing worth a partial snapshot.
            partial = next((e for e in events if e["type"] == "partial_ready"), None)
            done = next(e for e in events if e["type"] == "done")
            if partial is not None:
                partial_usage = partial["model_usage"]
                assert partial_usage["outbound"] >= 1
                statuses = {a["status"] for a in partial_usage["attempt_records"] if a["outbound"]}
                assert "ok" not in statuses  # in-flight is not a success terminal

            # The final ledger: exactly the real outbound, cancelled terminal,
            # honest unknown usage — the stream never delivered any data.
            final_usage = done["model_usage"]
            assert final_usage["outbound"] >= 1
            assert observed["count"] == server_seen, "a cancelled run must not send extra requests"
            records = final_usage["attempt_records"]
            statuses = {a["status"] for a in records if a["outbound"]}
            assert statuses == {"cancelled_in_flight"}
            assert all(a["usage_presence"] != "provided" for a in records)
            assert final_usage["completeness"] == "unknown"

            report_id = done["report_id"]
            dims_path = reports_dir / f"{report_id}_dims.json"
            payload = json.loads(dims_path.read_text(encoding="utf-8"))
            assert payload["model_usage"] == final_usage
            detail = client.get(f"/reports/{report_id}").json()["data"]
            assert detail["model_usage"] == final_usage

            from src.storage import LLMUsage
            from src.services import deep_research_service as service

            database = service.get_db()
            with database.get_session() as session:  # type: ignore[attr-defined]
                rows = session.query(LLMUsage).all()
            # Only dispatched Agent calls own unknown rows on cancellation.
            expected = [a for a in records if a["outbound"] and a["entry"] == "agent"]
            assert sorted(row.id for row in rows) == sorted(a["usage_record_id"] for a in expected)
            assert all(row.normalized_total_tokens is None and row.cache_observation == "no_usage" for row in rows)
            assert all(a["usage_record_id"] is None for a in records if not a["outbound"])
            assert len(rows) <= observed["count"]
    finally:
        observed["hold_models"] = False
        observed.pop("hold_seconds", None)


def test_malformed_business_json_attributes_parse_error(report_http: tuple[str, dict[str, Any], Path]) -> None:
    """A malformed researcher answer: transport ok, structured parse fails.

    The consuming entry (explore agent JSON extraction) attributes the parse
    failure to the attempt that just returned; its provider usage stays on
    the audit row.
    """
    base, observed, reports_dir = report_http
    observed["legacy_text"] = 1  # plain-text answer, not valid researcher JSON
    run_id = uuid4().hex
    with httpx.Client(base_url=base, timeout=60, trust_env=False) as client:
        response = client.post("/generate/stream", json=request_body(run_id))
        done = next(e for e in _events(response.text) if e["type"] == "done")
        assert done["status"] in {"success", "partial"}, done
        records = done["model_usage"]["attempt_records"]
        parse_failed = [a for a in records if a["status"] == "parse_error"]
        assert parse_failed, "malformed answer must be attributed as parse_error"
        assert all(a["usage_record_id"] is not None for a in parse_failed if a["usage_presence"] == "provided")
    observed["legacy_text"] = 0


def test_usage_records_expose_normalized_completeness(report_http: tuple[str, dict[str, Any], Path]) -> None:
    """Stored usage rows: full, zero, prompt-only and absent keep distinct truth.

    Normalized NULL fields stay NULL (no legacy-zero padding); the record
    completeness marker distinguishes known / partial / unknown per row.
    """
    base, observed, reports_dir = report_http
    from datetime import datetime

    from src.llm.usage import normalize_litellm_usage
    from src.services import deep_research_service as service

    database = service.get_db()
    shapes = {
        "full": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        "zero": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "prompt_only": {"prompt_tokens": 10},
    }
    from src.storage import persist_llm_usage

    for name, payload in shapes.items():
        persist_llm_usage(normalize_litellm_usage(payload, model="fixture"), "fixture", call_type="analysis")

    from_dt = datetime(2000, 1, 1)
    to_dt = datetime(2100, 1, 1)
    rows = database.get_llm_usage_records(from_dt, to_dt, limit=10)
    by_shape = {}
    for row in rows[:3]:
        key = (row["prompt_tokens"], row["completion_tokens"], row["total_tokens"], tuple(sorted(row["unknown_fields"])))
        by_shape[key] = row["completeness"]
    # full: all fields known → complete
    assert by_shape[(10, 5, 15, ())] == "known"
    # zero: provider-confirmed zero → complete, zeros are real values
    assert by_shape[(0, 0, 0, ())] == "known"
    # prompt-only: completion/total unknown → partial, never padded with 0
    assert by_shape[(10, 0, 0, ("completion_tokens", "total_tokens"))] == "partial"


@pytest.fixture
def reject_http(report_http: tuple[str, dict[str, Any], Path], usage_provider: tuple[str, dict[str, Any]]) -> tuple[tuple[str, dict[str, Any], Path], dict[str, Any]]:
    """Same report stack with the model loopback switched to the reject provider."""
    from src.config import get_config

    base, state = usage_provider
    cfg = get_config()
    cfg.llm_model_list = [{"model_name": "openai/fixture", "litellm_params": {"model": "openai/fixture", "api_base": base, "api_key": "fixture-key"}}]
    state["mode"] = "reject"
    return report_http, state


def test_model_http_reject_keeps_prepared_facts_in_saved_report(reject_http: tuple[tuple[str, dict[str, Any], Path], dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    """issue #56 A2: prepared qualified facts survive a real SDK HTTP rejection.

    The provider 429s both pilot outbounds. Real in this test: preparation,
    runners, admission, SDK transport, degradation, save and history read.
    The shared context is the report fixture's stubbed assembly boundary with
    typed stage-zero materials injected below — assembly itself is covered by
    the root frozen-supplier probes, not here. Saved and history-read dims
    keep the prepared scalars with source/unit/period qualification; scores
    stay null and statuses stay degraded. issue #64：注入的 institution 块是
    刻意保留的退役遗留输入，新报告必须忽略它；仅期望输出随退役变化——
    capital 保留事实只含市值锚点与 Choice 资金窗口（单日/5/10 交易日），
    旧机构字段不得复活。
    """
    import json

    from src.agent.deep_research import orchestrator

    (base, observed, reports_dir), state = reject_http
    history = [
        {"date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}", "open": 10 + i * 0.1, "high": 11 + i * 0.1,
         "low": 9 + i * 0.1, "close": 10 + i * 0.1, "volume": 1000}
        for i in range(260)
    ]
    qualified = {"source": "choice", "value": 2050000000000.0, "unit": "currency_base", "currency": "CNY",
                 "period": None, "observed_at": "2026-10-15T15:00:00+08:00",
                 "quality": {"status": "single_source", "reason_codes": ["single_source_unverified"]},
                 "rule_eligible": True}
    original_builder = orchestrator.build_shared_context

    def with_prepared_facts(*args: Any, **kwargs: Any) -> Any:
        context = original_builder(*args, **kwargs)
        # Deterministic stage-zero materials: quote, history, qualified market
        # caps and the institution block, all zero extra outbound. issue #64：
        # institution 块是刻意的退役遗留输入——完整退役契约要求旧字段即使存在
        # 也不得复活进新报告；下方断言验证它不再被消费/留存。
        context.history = history
        context.history_source = "fixture-source"
        context.quote = {"price": 50.0, "source": "fixture",
                         "field_meta": {"current_price": {"source": "fixture", "unit": "currency_base",
                                                          "quality": {"status": "unverified"}}}}
        context.fundamental = {
            "market_cap": 2050000000000.0,
            "field_meta": {"total_mv": dict(qualified, field="total_mv"),
                           "circ_mv": dict(qualified, field="circ_mv", value=2000000000000.0)},
            "institution": {"status": "ok", "data": {"institution_holding_change": -1.25},
                            "field_meta": {"institution_holding_change": {
                                "source": "choice", "unit": "percentage_point", "period": "2026中报",
                                "caliber": "top10_shareholders", "period_basis": "YTD",
                                "quality": {"status": "single_source", "reason_codes": ["single_family"]},
                                "rule_eligible": True}}},
        }
        return context

    monkeypatch.setattr(orchestrator, "build_shared_context", with_prepared_facts)
    run_id = uuid4().hex
    with httpx.Client(base_url=base, timeout=90, trust_env=False) as client:
        done = next(e for e in _events(client.post(
            "/generate/stream", json=request_body(run_id, dims=["technical", "capital"])).text) if e["type"] == "done")
        report_id = done["report_id"]
        payload = json.loads((reports_dir / f"{report_id}_dims.json").read_text(encoding="utf-8"))
        detail = client.get(f"/reports/{report_id}").json()["data"]

    # Both pilot outbounds really happened and were really rejected.
    assert done["model_usage"]["outbound"] == state["count"] == 2
    outbound = [a for a in done["model_usage"]["attempt_records"] if a["outbound"]]
    assert sorted(a["dim"] for a in outbound) == ["capital", "technical"]
    assert all(a["status"] != "ok" for a in outbound)
    assert done["status"] == "partial"  # retained facts keep the report honest but partial

    by_dim = {dim: payload["dimensions"][dim] for dim in ("technical", "capital")}
    for dim in ("technical", "capital"):
        assert by_dim[dim] == done["dimensions"][dim]
        assert by_dim[dim]["status"] == "degraded" and by_dim[dim]["score"] is None
    capital_facts = {fact["label"]: fact for fact in by_dim["capital"]["retained_facts"]}
    assert {"总市值", "流通市值", "单日主力净流入", "5交易日主力净流入", "10交易日主力净流入"} <= set(capital_facts)
    assert capital_facts["总市值"]["value"] == "2050000000000.0"
    assert capital_facts["总市值"]["unit"] == "currency_base / CNY"
    assert "single_source" in capital_facts["总市值"]["qualification"]
    assert all("机构" not in label for label in capital_facts), "机构持仓评分已退役，不得再进入资金保留事实"
    technical_facts = {fact["label"]: fact for fact in by_dim["technical"]["retained_facts"]}
    assert {"20日均线", "6日RSI", "最近交易日收盘", "价格"} <= set(technical_facts)
    assert technical_facts["20日均线"]["source"] == "代码指标计算，日线来源 fixture-source"
    assert technical_facts["最近交易日收盘"]["source"] == "fixture-source"
    assert detail["model_usage"] == done["model_usage"]
    assert detail["run_id"] == run_id
    # 历史读取的维度与落盘产物逐字段一致（不只是 usage 一致），
    # 且渲染正文保留市值原值与资金窗口的实际资料
    for dim in ("technical", "capital"):
        assert detail["dimensions"][dim] == payload["dimensions"][dim]
    assert "2050000000000.0" in detail["markdown"]
    assert "单日主力净流入" in detail["markdown"]


def _qualified_market_cap_field(field: str, value: float, observed_at: str = "2026-10-15T15:00:00+08:00") -> dict[str, Any]:
    """合格市值锚点的字段级资格记录（与拒绝反例同构）。

    资金 ``main_inflow`` 走 ``adopted_field_record`` 资格重推导（按真实当前
    时间判 stale），必须携带测试时即时的新鲜观测时点——这正是真实阶段 0
    同日 fresh 块的形态（issue #64/B2）；市值锚点只被纯读取，冻结时点不变。
    """
    return {"source": "choice", "value": value, "unit": "currency_base", "currency": "CNY",
            "period": None, "observed_at": observed_at,
            "quality": {"status": "single_source", "reason_codes": ["single_source_unverified"]},
            "rule_eligible": True, "field": field}


def test_pilot_single_pass_success_sends_one_streamed_request_per_dim_and_saves_adopted_report(
    report_http: tuple[str, dict[str, Any], Path], monkeypatch: pytest.MonkeyPatch,
    record_property: Callable[[str, Any], None],
) -> None:
    """issue #161 正常入口·充分资料：两维各恰好一次真实流式分析出站并采纳进报告。

    沿用拒绝反例的装配边界——阶段 0 资料（行情/日线/合格市值锚点/合格资金
    三窗口）由测试注入共享上下文，本场景不验证数据装配本身。真实部分：
    /generate/stream → 编排/准入/SDK 流式传输/解析/采纳/SQLite 审计/sidecar/
    保存/历史读。测试服务按请求内真实任务标记返回对应维度的正确结构化响应，
    服务端逐请求记录标记与 stream；整份 HTTP 计数与两维计数分列，未识别
    请求不默认归入两维，与产品账本同 run 对账。
    """

    from src.agent.deep_research import orchestrator

    base, observed, reports_dir = report_http
    # issue #161 证据开关：仅本用例启用服务端逐请求分类/记录与试点结构化载荷。
    observed["pilot_evidence"] = True
    from datetime import datetime, timedelta, timezone

    # 阶段 0 资金块的观测时点/截至日按测试时刻即时生成：资格层按真实当前
    # 时间判 stale，同日 fresh 块才有 rule_eligible（真实取数日历保证的形态）。
    now_cn = datetime.now(timezone(timedelta(hours=8))) - timedelta(minutes=1)
    as_of_date = now_cn.date().isoformat()
    observed_at = now_cn.isoformat()
    history = [
        {"date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}", "open": 10 + i * 0.1, "high": 11 + i * 0.1,
         "low": 9 + i * 0.1, "close": 10 + i * 0.1, "volume": 1000}
        for i in range(260)
    ]
    original_builder = orchestrator.build_shared_context

    def with_sufficient_materials(*args: Any, **kwargs: Any) -> Any:
        context = original_builder(*args, **kwargs)
        context.history = history
        context.history_source = "fixture-source"
        context.quote = {"price": 50.0, "source": "fixture",
                         "field_meta": {"current_price": {"source": "fixture", "unit": "currency_base",
                                                          "quality": {"status": "unverified"}}}}
        context.fundamental = {
            "market_cap": 2050000000000.0,
            "field_meta": {"total_mv": _qualified_market_cap_field("total_mv", 2050000000000.0),
                           "circ_mv": _qualified_market_cap_field("circ_mv", 2000000000000.0)},
            # 阶段 0 合格资金块：三窗口共同截至同一实际日期，量纲已知（issue #58 复用边界）。
            "capital_flow": {
                "status": "ok",
                "data": {"stock_flow": {"source": "choice", "currency": "CNY",
                                        "main_net_inflow": 120000000.0, "inflow_5d": 350000000.0,
                                        "inflow_10d": 600000000.0, "as_of_date": as_of_date,
                                        "coverage": {"1": {"complete": True}, "5": {"complete": True},
                                                     "10": {"complete": True}}}},
                "field_meta": {"main_inflow": _qualified_market_cap_field("main_inflow", 120000000.0,
                                                                          observed_at=observed_at)},
            },
        }
        return context

    monkeypatch.setattr(orchestrator, "build_shared_context", with_sufficient_materials)
    from datetime import datetime

    from src.services import deep_research_service as service

    database = service.get_db()
    audit_started_at = datetime.now()
    run_id = uuid4().hex
    done, payload, detail, wall_seconds = _run_generate_and_read(
        base, reports_dir, run_id, dims=["technical", "capital"])
    audit_finished_at = datetime.now()

    # 服务端真实收到的每个请求：整份 HTTP 计数与两维计数分列；
    # 恰好技术/资金各一次，全部走流式传输，无其他用途请求。
    served: list[dict[str, Any]] = observed["requests"]
    assert len(served) == observed["count"] == 2
    assert sorted(r["marker"] for r in served) == ["capital", "technical"]
    assert all(r["stream"] is True for r in served)

    # 产品账本同一 run：每维恰好一次成功出站（单轮 step1，无工具循环），
    # 供应商 usage 全部提供且落审计行，服务端计数与账本出站一致。
    usage = done["model_usage"]
    assert usage["outbound"] == 2
    _record_pilot_evidence(record_property, usage, wall_seconds)
    outbound = [a for a in usage["attempt_records"] if a["outbound"]]
    assert sorted(a["dim"] for a in outbound) == ["capital", "technical"]
    assert all(a["entry"] == "agent" and a["purpose"] == "step1" and a["status"] == "ok" for a in outbound)
    assert all(a["usage_presence"] == "provided" and a["usage_record_id"] is not None for a in outbound)
    assert usage["completeness"] == "complete"
    assert usage["known"]["total_tokens"] == 4  # 2 tokens per served call, both provided

    # SQLite 审计对账（既有临时报告库，真实 HTTP 工作的有界区间）：恰好两条
    # 审计行，行 id 与两维出站的 usage_record_id 互异且一一对应，逐行用量
    # 为供应商实际提供的 (1,1,2)。
    rows = database.get_llm_usage_records(audit_started_at, audit_finished_at, limit=10)
    assert len(rows) == 2, rows
    assert sorted(row["id"] for row in rows) == sorted(a["usage_record_id"] for a in outbound)
    assert len({row["id"] for row in rows}) == 2
    for row in rows:
        assert (row["prompt_tokens"], row["completion_tokens"], row["total_tokens"]) == (1, 1, 2)

    # 保存产物：两维真实采纳（status ok、评分/正文来自测试服务的结构化响应）。
    by_dim = {dim: payload["dimensions"][dim] for dim in ("technical", "capital")}
    for dim in ("technical", "capital"):
        assert by_dim[dim] == done["dimensions"][dim]
        assert by_dim[dim]["status"] == "ok"
    assert by_dim["technical"]["score"] == 62
    assert by_dim["technical"]["chanlun_summary"]
    assert by_dim["capital"]["flow_score"] == 58
    assert by_dim["capital"]["score"] == 58  # 资金总分 = 合格 flow_score（issue #64）
    assert "资金面温和流入" in by_dim["capital"]["narrative"]
    assert "主力净流入" in by_dim["capital"]["flow_summary"]  # 固定资金事实覆写（issue #56）
    assert by_dim["capital"]["adoption_evidence"]["outcome"] == "adopted"

    # 历史读取与落盘产物一致，渲染正文携带采纳的分析内容与阶段 0 实际资料。
    assert detail["model_usage"] == usage
    assert detail["run_id"] == run_id
    for dim in ("technical", "capital"):
        assert detail["dimensions"][dim] == payload["dimensions"][dim]
    assert "趋势偏多" in detail["markdown"]  # 技术采纳正文渲染
    assert "资金面温和流入" in detail["markdown"]  # 资金采纳正文渲染
    assert "12,000.00 万元" in detail["markdown"]  # 合格单位换算的固定资金事实


def test_pilot_missing_qualified_material_never_dispatches_models_and_saves_honest_gaps(
    report_http: tuple[str, dict[str, Any], Path], monkeypatch: pytest.MonkeyPatch,
    record_property: Callable[[str, Any], None],
) -> None:
    """issue #161 正常入口·两维都无合格资料：零模型派发，报告如实降级。

    冻结共享上下文去掉行情/日线/市值/资金块；真实有界补取的返回值整体去除
    （外部数据边界替换：技术日线与资金流交易日历窗口均不可达）。真实部分
    同上：/generate/stream → 编排/研究员备料门控/保存/历史读。零 HTTP、零
    出站、零审计行；两维保留真实缺口原因。
    """

    from src.agent.deep_research import orchestrator
    from src.agent.tools import data_tools
    from src.services import history_loader

    base, observed, reports_dir = report_http
    # issue #161 证据开关：仅本用例启用服务端逐请求分类/记录与试点结构化载荷。
    observed["pilot_evidence"] = True
    original_builder = orchestrator.build_shared_context

    def without_qualified_materials(*args: Any, **kwargs: Any) -> Any:
        context = original_builder(*args, **kwargs)
        context.quote = {}
        context.history = []
        context.history_source = ""
        context.fundamental = {}
        return context

    monkeypatch.setattr(orchestrator, "build_shared_context", without_qualified_materials)
    monkeypatch.setattr(history_loader, "load_history_df", lambda stock_code, days=250: (None, ""))
    monkeypatch.setattr(data_tools, "_handle_get_capital_flow",
                        lambda stock_code, include_sector_flows=True: {
                            "stock_code": stock_code, "status": "error",
                            "error": "fixture: capital flow unavailable"})

    from datetime import datetime

    from src.services import deep_research_service as service

    database = service.get_db()
    audit_started_at = datetime.now()
    run_id = uuid4().hex
    done, payload, detail, wall_seconds = _run_generate_and_read(
        base, reports_dir, run_id, dims=["technical", "capital"])
    audit_finished_at = datetime.now()

    # 服务端零请求、账本零出站、零审计行：备料门控早退，不启动任何模型。
    assert observed.get("requests") == []
    assert observed["count"] == 0
    usage = done["model_usage"]
    assert usage["outbound"] == 0
    _record_pilot_evidence(record_property, usage, wall_seconds)
    assert usage["completeness"] == "no_outbound"
    assert all(not a["outbound"] for a in usage["attempt_records"])
    # 零审计行落在真实边界：既有临时报告库在上述有界区间内无任何 llm_usage 记录。
    assert database.get_llm_usage_records(audit_started_at, audit_finished_at, limit=10) == []

    # 两维诚实降级并保存真实缺口原因；历史读取与落盘产物逐字段一致。
    by_dim = {dim: payload["dimensions"][dim] for dim in ("technical", "capital")}
    for dim in ("technical", "capital"):
        assert by_dim[dim] == done["dimensions"][dim]
        assert by_dim[dim]["status"] == "degraded" and by_dim[dim]["score"] is None
        assert "未启动模型" in by_dim[dim]["degraded_reason"]
    assert "行情、日线、指标、结构均缺失" in by_dim["technical"]["degraded_reason"]
    assert "资金流数据不可用" in by_dim["capital"]["degraded_reason"]
    assert detail["model_usage"] == usage
    assert detail["run_id"] == run_id
    for dim in ("technical", "capital"):
        assert detail["dimensions"][dim] == payload["dimensions"][dim]


def test_refresh_keeps_failed_and_corrected_usage_with_dimension(report_http, choice_transport) -> None:
    from datetime import datetime
    from src.services import deep_research_service as service

    base, observed, reports = report_http
    observed["corrected_usage"] = True
    [primary] = choice_transport.llm_model_list
    params = primary["litellm_params"]
    choice_transport.llm_model_list.insert(0, {
        **primary, "litellm_params": {**params, "api_base": params["api_base"].replace("/v1", "/reject/v1")},
    })
    run_id = uuid4().hex
    done, payload, detail, _ = _run_generate_and_read(base, reports, run_id, ["fundamental", "intel"])
    usage = done["model_usage"]
    assert usage == payload["model_usage"] == detail["model_usage"]
    assert observed["count"] == usage["outbound"] == 2
    assert usage["known"]["total_tokens"] == 12
    failed, success = usage["attempt_records"]
    assert failed["status"] == "provider_error" and success["status"] == "ok"
    rows = service.get_db().get_llm_usage_records(datetime(2000, 1, 1), datetime(2100, 1, 1), limit=10)
    assert len(rows) == 2
    for attempt, total in [(failed, 7), (success, 5)]:
        assert attempt["dim"] == "intel" and attempt["run_id"] == run_id
        assert attempt["usage_provided"]["total_tokens"] == total
        [row] = [r for r in rows if r["id"] == attempt["usage_record_id"]]
        assert row["total_tokens"] == total
    assert done["available_dim_reports"] == detail["available_dim_reports"]
    assert "intel" in done["available_dim_reports"]
    with httpx.Client(base_url=base, timeout=10, trust_env=False) as client:
        url = f"/reports/{done['report_id']}/dims/intel"
        view = client.get(url)
        assert view.status_code == 200 and view.text
        assert client.get(url, params={"download": 1}).text == view.text
    assert observed["count"] == 2
