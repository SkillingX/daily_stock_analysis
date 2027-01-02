"""Dual-track admission, cache isolation and durable provider receipts."""
from pathlib import Path
from typing import Any

import pytest

from src.core.research_run import ResearchRun
from src.services import deep_research_service as service
from tests.test_research_responses import (
    Route, config_guard as config_guard, provider as provider, route as route,
)


def test_invalid_route_precedes_day_cache(route: Route, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stale success cannot mask a broken dedicated deployment."""
    load, state = route
    load(reasoning_effort="none")
    monkeypatch.setattr(service, "_report_cache", {
        service._date_key("600519"): ("old", 1, {"report_id": "old", "status": "success"}),
    })
    with pytest.raises(ValueError, match="DEEP_RESEARCH_LITELLM_CONFIG"):
        service.deep_research_service.generate_report("600519", "fixture")
    assert state["count"] == 0


@pytest.fixture
def isolated_report(route: Route, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Route:
    """Run the actual API, orchestration and storage with frozen stock inputs."""
    from src.agent.deep_research import orchestrator, explore_agents
    from src.agent.tools.registry import ToolRegistry
    from src.deep_research_dims import dim_cache
    from src.deep_research_dims.context import SharedContext

    monkeypatch.setattr(service, "_DEEP_RESEARCH_DIR", tmp_path / "reports")
    monkeypatch.setattr(service, "_report_cache", {})
    monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(explore_agents, "_registry_source", ToolRegistry)
    monkeypatch.setattr(orchestrator, "build_shared_context",
                        lambda code, name: SharedContext(code, name, "2026-12-30", fundamental={"research": {}}))
    return route


def business_stream(*, usage: bool = True, finish: str = "completed") -> dict[str, Any]:
    """A valid business block with optional reporting or truncation."""
    import json
    from tests.test_issue124_specialty_e2e import _BUSINESS_PAYLOAD

    terminal = {"type": "response." + finish, "response": {
        "usage": {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13},
    } if usage else {}}
    return {"mode": "sse_then_drop", "frames": [
        {"type": "response.output_text.delta", "delta": json.dumps(_BUSINESS_PAYLOAD)}, terminal,
    ]}


def test_report_admission_history_and_cache(isolated_report: Route, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real SSE report and subsequent reads share a single provider receipt."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.v1.endpoints.deep_research import router
    from tests.test_issue64_no_target_mode import _sse_events

    load, state = isolated_report
    config = load()
    config.ifind_http_announcements = True
    config.enable_ifind_http_api = True
    config.ifind_http_refresh_token = "fixture"
    config.data_source_profile = "choice"
    from data_provider import ifind_http_daily_adapter as http
    posts = []
    monkeypatch.setattr(http, "_resolve_access_token", lambda *a, **kw: "fixture")

    def catalog(*args, **kw):
        posts.append(kw["label"])
        return 200, b'{"errorcode":0,"tables":[],"dataVol":0}'

    monkeypatch.setattr(http, "_http_api_curl_post", catalog)
    config.litellm_model = config.agent_litellm_model = ""
    config._agent_mode_explicit = False
    assert not config.is_agent_available()
    app = FastAPI()
    app.include_router(router)
    body = dict(stock_code="600519", stock_name="fixture", dims=["business"])
    state["script"] = [business_stream(), business_stream()]
    with TestClient(app) as client:
        events = _sse_events(client.post("/generate/stream", json=body))
        done = events[-1]
        assert done["type"] == "done" and done["status"] == "success", done.get("message")
        usage = done["model_usage"]
        assert usage["route"]["reasoning_effort"] == "medium"
        assert usage["known"]["total_tokens"] == 13 and usage["completeness"] == "complete"
        assert usage["attempt_records"][0]["usage_record_id"]
        path = "/reports/" + done["report_id"]
        assert client.get(path).json()["data"]["model_usage"] == usage
        assert client.get(path + "/markdown").text == done["markdown"]
        assert client.get(path + "/dims").json()["data"]["model_usage"] == usage
        cached = _sse_events(client.post("/generate/stream", json=body))[-1]
        assert cached["cache_hit"] and cached["model_usage"] == usage
        assert posts == ["announcements"]
        assert cached["announcements"] == done["announcements"] == client.get(path).json()["data"]["announcements"]
        assert done["announcements"]["status"] == "empty"
        assert cached["run_id"] != usage["origin_run_id"] and state["count"] == 1
        load(api_key="")
        rejected = _sse_events(client.post("/generate/stream", json=body))
        assert rejected[0]["type"] == "accepted" and rejected[-1]["type"] == "error"
        assert "DEEP_RESEARCH_LITELLM_CONFIG" in rejected[-1]["message"]
        config = load()
        config._agent_mode_explicit, config.agent_mode = True, False
        assert client.post("/generate/stream", json=body).status_code == 400
        config._agent_mode_explicit = False
        assert client.delete(path).status_code == 200 and client.get(path).status_code == 404
        assert not service._report_cache
        fresh = _sse_events(client.post("/generate/stream", json=dict(body, force_refresh=True)))[-1]
        assert fresh["status"] == "success" and state["count"] == 2
        assert "test-key" not in str(fresh)


@pytest.mark.parametrize("finish,usage", [("completed", False), ("incomplete", True)])
def test_report_usage_boundaries(isolated_report: Route, finish: str, usage: bool) -> None:
    """No fabricated receipt for missing usage, and no success for an incomplete stream."""
    load, state = isolated_report
    load()
    state["script"] = [business_stream(usage=usage, finish=finish)]
    result = service.deep_research_service.generate_report("600519", "fixture", dims=["business"])
    summary = result["model_usage"]
    record, = summary["attempt_records"]
    assert state["count"] == summary["outbound"] == 1
    from src.storage import LLMUsage

    assert record["entry"] == "agent" and record["usage_record_id"] is not None
    with service.get_db().get_session() as session:
        row = session.query(LLMUsage).one()
        assert row.id == record["usage_record_id"]
        assert row.normalized_total_tokens == (13 if usage else None)
        if not usage:
            assert row.cache_observation == "no_usage" and not record["usage_provided"]
    if finish == "incomplete":
        assert result["status"] != "success" and record["status"] == "truncated"
    else:
        assert summary["completeness"] == "unknown" and record["usage_presence"] == "absent"


def test_snapshot_and_dimension_ownership(isolated_report: Route) -> None:
    """A changed account cannot inherit generated business prose or change an accepted request."""
    from src.deep_research_dims import dim_cache
    from src.agent.deep_research.responses import ReportResponses
    from src.core.research_run import standalone_specialty_scope

    load, state = isolated_report
    original = load()
    run = ResearchRun(30, report_config=service.snapshot_report_config(original))
    first = ReportResponses(run.report_config)
    original.research_deployments[0]["litellm_params"]["api_key"] = "other-credential"
    assert first.scope != ReportResponses(original).scope
    plain = dim_cache._cache_path("600519", "business")
    facts = dim_cache._cache_path("600519", "fundamental")
    state["script"] = [business_stream(), business_stream()]
    service.deep_research_service.generate_report("600519", "fixture", dims=["business"], run=run)
    assert state["requests"][0]["auth_values"] == ["Bearer test-key"]
    assert run.model_scope == first.scope
    with run.bind():
        assert dim_cache._cache_path("600519", "business") != plain
        assert dim_cache._cache_path("600519", "fundamental") == facts
        with standalone_specialty_scope(None, run.deadline):
            assert dim_cache._cache_path("600519", "business") == plain
    service.deep_research_service.generate_report("600519", "fixture", dims=["business"])
    assert state["requests"][1]["auth_values"] == ["Bearer other-credential"]


def test_repaired_exploration_and_cancelled_cache(isolated_report: Route) -> None:
    """Retain the failed attempt, adopt repaired JSON and honor a stop before returning cached prose."""
    from src.core.research_run import ResearchStopped

    load, state = isolated_report
    load()
    malformed = business_stream()
    malformed["frames"][0]["delta"] = "[]"
    state["script"] = [malformed, business_stream()]
    generate = service.deep_research_service.generate_report
    report = generate("600519", "fixture", dims=["business"])
    assert report["model_usage"]["by_status"] == {"parse_error": 1, "ok": 1}
    assert report["status"] == "success" and service._report_cache
    stopped = ResearchRun(20)
    stopped.stop("cancelled")
    with pytest.raises(ResearchStopped):
        generate("600519", "fixture", dims=["business"], run=stopped)
    assert state["count"] == 2 and not stopped.attempts


def test_short_final_read(isolated_report: Route) -> None:
    """A short final response falls back to the template without claiming a valid model conclusion."""
    from types import SimpleNamespace
    from src.agent.deep_research.orchestrator import _generate_final_conclusion
    from src.agent.deep_research.responses import ReportResponses

    load, state = isolated_report
    adapter = ReportResponses(load())
    short = business_stream()
    short["frames"][0]["delta"] = "好"
    state["script"] = [short]
    run = ResearchRun(30, model_scope=adapter.scope)
    dims = {key: SimpleNamespace(status="ok") for key in (
        "fundamental", "capital", "scenarios", "conclusion", "signal",
    )}
    with run.bind():
        assert _generate_final_conclusion(adapter, "fixture", "600519", dims, []) == ""
    assert run.attempts[0].status == "parse_error" and run.attempts[0].usage_record_id


@pytest.mark.parametrize("call_timeout,expected", [(20, "response_total"), (1, "call_budget")])
def test_timeout_attribution(isolated_report: Route, call_timeout: int, expected: str) -> None:
    """Distinguish the provider window from a shorter caller deadline."""
    from src.agent.deep_research.responses import ReportResponses
    from src.llm.attempt import ENTRY_MANAGER_WRITEUP, attempt_scope

    load, state = isolated_report
    cfg = load()
    cfg.llm_stream_response_timeout = 1.5
    cfg.llm_stream_first_chunk_timeout = 5
    adapter = ReportResponses(cfg)
    run = ResearchRun(30, model_scope=adapter.scope, report_config=cfg)
    state["script"] = [{"mode": "drip", "for_seconds": 4}]
    with run.bind(), attempt_scope(ENTRY_MANAGER_WRITEUP, "test"):
        reply = adapter.call_text([{"role": "user", "content": "fixture"}], timeout=call_timeout)
    assert reply.provider == "error" and state["count"] == 1
    assert run.attempts[0].timeout_phase == expected


@pytest.mark.parametrize("status", [200, 429])
def test_engine_timeout_after_headers(
    isolated_report: Route, monkeypatch: pytest.MonkeyPatch, status: int,
) -> None:
    """The upstream reader can expire before the local deadline poll sees the same timeout."""
    from unittest.mock import Mock
    from src.agent.deep_research.responses import ReportResponses
    import httpx
    from src.llm import native_engine, native_types
    from src.llm.analysis_transport import _AnalysisPump
    from src.llm.attempt import ENTRY_MANAGER_WRITEUP, attempt_scope

    load, state = isolated_report
    cfg = load()
    adapter = ReportResponses(cfg)
    run = ResearchRun(30, model_scope=adapter.scope, report_config=cfg)
    if status == 200:
        state["script"] = [business_stream()]
        reader = Mock(side_effect=native_types.NativeTimeoutError("reader timeout"))
        monkeypatch.setattr(_AnalysisPump, "_frames", reader)
    else:
        state["script"] = [{"mode": "status", "code": 429}]
        reader = Mock(side_effect=httpx.ReadTimeout("error body timeout"))
        monkeypatch.setattr(native_engine, "_read_response_bounded", reader)
    with run.bind(), attempt_scope(ENTRY_MANAGER_WRITEUP, "test"):
        reply = adapter.call_text([{"role": "user", "content": "fixture"}], timeout=1)
    reader.assert_called_once()
    assert reply.provider == "error" and state["count"] == 1
    if status == 200:
        assert run.attempts[0].timeout_phase == "call_budget"
    else:
        assert reply.content == "Responses rate limited" and not run.attempts[0].timeout_phase


def test_inflight_cancel_with_receipt(isolated_report: Route, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop while a real stream holds a slot. Check both admission conflicts and durable late usage."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from uuid import uuid4
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.v1.endpoints.deep_research import router
    from src.llm.analysis_transport import _AnalysisPump
    from tests.test_issue64_no_target_mode import _sse_events

    load, state = isolated_report
    load()
    observed = threading.Event()
    original = _AnalysisPump._observe_response

    def record(pump: _AnalysisPump, event: dict[str, Any], name: str) -> None:
        """Synchronize on receipt observation without simulating the transport."""
        original(pump, event, name)
        if pump.latest:
            observed.set()

    monkeypatch.setattr(_AnalysisPump, "_observe_response", record)
    state["script"] = [dict(mode="sse_then_drip", frames=[
        {"type": "response.in_progress", "usage": {"input_tokens": 3}},
    ], for_seconds=12)]
    app = FastAPI()
    app.include_router(router)
    rid = uuid4().hex
    body = dict(stock_code="600519", stock_name="fixture", dims=["business"], run_id=rid)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(TestClient(app).post, "/generate/stream", json=body)
        assert observed.wait(8)
        for conflict in (dict(body, run_id=uuid4().hex), dict(body, stock_code="600518")):
            assert client.post("/generate/stream", json=conflict).status_code == 409
        assert client.post(f"/runs/{rid}/cancel").status_code == 200
        terminal = _sse_events(running.result(timeout=10))[-1]
        assert terminal["end_reason"] == "cancelled" and terminal["status"] != "success"
        assert state["count"] == 1
        usage = terminal["model_usage"]
        record_row, = usage["attempt_records"]
        assert record_row["status"] == "cancelled_in_flight" and record_row["usage_record_id"]
        assert record_row["usage_provided"] == {"input_tokens": 3}
        if terminal["report_id"]:
            detail = client.get("/reports/" + terminal["report_id"]).json()["data"]
            assert detail["model_usage"] == usage


def test_manager_empty_waves_are_not_success(isolated_report: Route) -> None:
    """Nonempty JSON with no usable prose must not be treated as successful manager output."""
    from src.agent.deep_research.responses import ReportResponses
    from src.deep_research_dims.manager_writeup import generate_manager_writeup
    from tests.test_manager_writeup_render import _dims

    load, state = isolated_report
    adapter = ReportResponses(load())
    short = business_stream()
    short["frames"][0]["delta"] = '{"section_narratives":{"business":"好"}}'
    state["script"] = [short] * 3
    run = ResearchRun(30, model_scope=adapter.scope)
    with run.bind():
        generate_manager_writeup(adapter, "fixture", "600519", _dims(), [])
    assert [a.status for a in run.attempts] == ["parse_error"] * 3


def test_scheduler_reload_cannot_erase_api_route(isolated_report: Route) -> None:
    """A scheduler reload in a shared process cannot silently reroute the API."""
    from fastapi import HTTPException
    from api.v1.endpoints.deep_research import _require_agent
    from src.config import Config

    load, state = isolated_report
    load()
    scheduler = Config.reload_for_scheduler()
    scheduler.litellm_model = "openai/ordinary"
    assert scheduler.research_deployments is None
    with pytest.raises(HTTPException, match="DEEP_RESEARCH_LITELLM_CONFIG"):
        _require_agent(scheduler)
    assert state["count"] == 0


def test_manager_terminal_extra_brace(isolated_report: Route) -> None:
    """Luna can complete wave C with one surplus closing brace. No retry or lost receipt."""
    import json
    from src.agent.deep_research.responses import ReportResponses
    from src.deep_research_dims.manager_writeup import generate_manager_writeup
    from tests.test_issue64_no_target_mode import _MANAGER_WAVE_A, _MANAGER_WAVE_B, _MANAGER_WAVE_C
    from tests.test_manager_writeup_render import _dims

    load, state = isolated_report
    adapter = ReportResponses(load())
    for payload in (_MANAGER_WAVE_A, _MANAGER_WAVE_B, _MANAGER_WAVE_C):
        stream = business_stream()
        text = json.dumps(payload, ensure_ascii=False)
        stream["frames"][0]["delta"] = text + ("}" if payload is _MANAGER_WAVE_C else "")
        state["script"].append(stream)
    run = ResearchRun(30, model_scope=adapter.scope)
    with run.bind():
        out = generate_manager_writeup(adapter, "fixture", "600519", _dims(), [])
    assert state["count"] == len(run.attempts) == 3
    assert all(a.status == "ok" and a.usage_record_id for a in run.attempts)
    assert out["section_narratives"]["business"] == _MANAGER_WAVE_C["section_narratives"]["business"]


def test_switch_reload_and_rollback(isolated_report: Route, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reload one file while a report is running, then switch back without rewriting history."""
    from concurrent.futures import ThreadPoolExecutor
    import os
    from threading import Event
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.v1.endpoints.deep_research import router
    from src.config import Config
    from src.llm.analysis_transport import _AnalysisPump
    from tests.test_issue64_no_target_mode import _sse_events

    load, state = isolated_report
    load()
    app = FastAPI()
    app.include_router(router)
    body = dict(stock_code="600519", stock_name="fixture", dims=["business"])
    path = "/generate/stream"
    received, resume = Event(), Event()
    original = _AnalysisPump._observe_response

    def pause(pump: _AnalysisPump, event: dict[str, Any], name: str) -> None:
        original(pump, event, name)
        if not received.is_set():
            received.set()
            assert resume.wait(10)

    monkeypatch.setattr(_AnalysisPump, "_observe_response", pause)
    for effort in ("medium", "medium", "high", "medium"):
        reply = business_stream()
        reply["frames"][-1]["response"]["reasoning"] = {"effort": effort}
        state["script"].append(reply)
    # A malformed first answer causes a second round after the deployment reload.
    state["script"][0]["frames"][0]["delta"] = "[]"
    with TestClient(app) as client, TestClient(app) as other, ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(other.post, path, json=body)
        try:
            assert received.wait(8)
            load(reasoning_effort="high")
            assert client.post(path, json=body).status_code == 409
        finally:
            resume.set()
        first = _sse_events(running.result(timeout=10))[-1]
        high = _sse_events(client.post(path, json=body))[-1]
        for report, effort in ((first, "medium"), (high, "high")):
            assert report["status"] == "success"
            usage = report["model_usage"]
            assert usage["route"]["reasoning_effort"] == effort
            assert usage["attempt_records"][0]["effort_echo"] == "matched"
        assert first["report_id"] != high["report_id"]
        assert _sse_events(client.post(path, json=body))[-1]["cache_hit"]
        load(reasoning_effort="none")
        assert _sse_events(client.post(path, json=body))[-1]["type"] == "error"
        deployment_path = os.environ["DEEP_RESEARCH_LITELLM_CONFIG"]
        for bound in (True, False):
            if not bound:
                monkeypatch.delenv("DEEP_RESEARCH_LITELLM_CONFIG")
                Config.reset_instance()
                assert Config.get_instance().research_deployments is None
            for report in (first, high):
                detail = client.get("/reports/" + report["report_id"]).json()["data"]
                assert detail["model_usage"] == report["model_usage"]
                assert detail["markdown"] == report["markdown"]
        monkeypatch.setenv("DEEP_RESEARCH_LITELLM_CONFIG", deployment_path)
        load(reasoning_effort="medium")
        cached = _sse_events(client.post(path, json=body))[-1]
        assert cached["cache_hit"] and cached["model_usage"] == first["model_usage"]
        assert state["count"] == 3
        fresh = _sse_events(client.post(path, json=dict(body, force_refresh=True)))[-1]
        assert fresh["status"] == "success"
        assert [req["body"]["reasoning"]["effort"] for req in state["requests"]] == [
            "medium", "medium", "high", "medium",
        ]


@pytest.mark.parametrize("echo", [None, "medium", "unknown-private-value"])
def test_effort_receipt(isolated_report: Route, echo: str | None) -> None:
    """Missing receipt is unknown. An explicit downgrade must not populate either cache."""
    load, state = isolated_report
    load(reasoning_effort="high")
    reply = business_stream()
    if echo:
        reply["frames"][-1]["response"]["reasoning"] = {"effort": echo}
    state["script"] = [reply, business_stream()]
    result = service.deep_research_service.generate_report("600519", "fixture", dims=["business"])
    record, = result["model_usage"]["attempt_records"]
    assert record["usage_record_id"] and state["count"] == 1
    assert record["effort_echo"] == ("mismatch" if echo else "missing")
    assert "unknown-private-value" not in str(result)
    if echo:
        assert result["status"] != "success" and record["status"] != "ok"
        retry = service.deep_research_service.generate_report("600519", "fixture", dims=["business"])
        assert retry["status"] == "success" and state["count"] == 2
    else:
        assert result["status"] == "success"


def test_dimension_reuse_without_parameter_learning(isolated_report: Route, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cold day cache still reuses only the same deployment's dimension prose."""
    from src.llm import upstream_generation_params as params

    load, state = isolated_report
    monkeypatch.setattr(params, "_GENERATION_PARAM_RECOVERY_CACHE", {})
    recovery = params.GenerationParamRecovery(omit_params=("reasoning_effort",))
    params.remember_litellm_generation_param_recovery("dedicated", recovery)
    learned = dict(params._GENERATION_PARAM_RECOVERY_CACHE)
    assert learned
    state["script"] = [business_stream() for _ in range(3)]
    for effort, alias, expected in (
        ("medium", "dedicated", 1), ("high", "dedicated", 2),
        ("medium", "dedicated", 2), ("medium", "other", 3),
    ):
        cfg = load(reasoning_effort=effort)
        cfg.research_deployments[0]["model_name"] = alias
        service._report_cache.clear()
        report = service.deep_research_service.generate_report("600519", "fixture", dims=["business"])
        assert report["status"] == "success" and state["count"] == expected
    assert [r["body"]["reasoning"]["effort"] for r in state["requests"]] == ["medium", "high", "medium"]
    assert params._GENERATION_PARAM_RECOVERY_CACHE == learned


def test_chat_snapshot_and_rollback(isolated_report: Route, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reload between API admission and dispatch must not change the account or cache owner."""
    from datetime import date
    import yaml
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.v1.endpoints.deep_research import router
    from src.config import Config
    from tests.test_issue64_no_target_mode import _sse_events
    from tests.test_llm_native_transport import _content_frame, _finish_frame, _usage_frame

    load, state = isolated_report
    params = dict(load().research_deployments[0]["litellm_params"], reasoning_effort="none")
    params.pop("api_surface")
    path = tmp_path / "ordinary.yaml"
    monkeypatch.setenv("LITELLM_CONFIG", str(path))
    monkeypatch.setenv("AGENT_LITELLM_MODEL", "ordinary")
    monkeypatch.setenv("LITELLM_FALLBACK_MODELS", "unused")
    monkeypatch.setenv("AGENT_MODE", "true")

    def chat(key: str) -> None:
        monkeypatch.delenv("DEEP_RESEARCH_LITELLM_CONFIG", raising=False)
        path.write_text(yaml.safe_dump({"model_list": [
            {"model_name": "ordinary", "litellm_params": dict(params, api_key=key)},
            # A fallback incompatible with Chat must not block a valid primary.
            {"model_name": "unused", "litellm_params": dict(
                params, api_surface="responses", api_version=date(2025, 2, 1),
            )},
        ]}))
        Config.reset_instance()

    original = service.DeepResearchService._generate_report

    def switch_after_accept(*args: Any, **kwargs: Any) -> dict[str, Any]:
        chat("second")
        return original(*args, **kwargs)

    streamed = dict(mode="sse", frames=[
        _content_frame(business_stream()["frames"][0]["delta"]), _finish_frame(), _usage_frame(),
    ])
    state["script"] = [streamed, business_stream(), streamed]
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        def generate() -> dict[str, Any]:
            body = dict(stock_code="600519", stock_name="fixture", dims=["business"])
            done = _sse_events(client.post("/generate/stream", json=body))[-1]
            assert done["status"] == "success"
            return done

        chat("first")
        with monkeypatch.context() as switch:
            switch.setattr(service.DeepResearchService, "_generate_report", switch_after_accept)
            first = generate()
        assert state["requests"][0]["auth_values"] == ["Bearer first"]
        monkeypatch.setenv("DEEP_RESEARCH_LITELLM_CONFIG", str(tmp_path / "dedicated.yaml"))
        load(reasoning_effort="high")
        high = generate()
        chat("second")
        second = generate()
        assert len({r["report_id"] for r in (first, high, second)}) == 3
        assert state["count"] == 3 and state["requests"][2]["auth_values"] == ["Bearer second"]
        chat("first")
        assert generate()["report_id"] == first["report_id"]
        service._report_cache.clear()
        assert generate()["model_usage"]["outbound"] == 0 and state["count"] == 3


def test_terminal_text_and_cache(isolated_report: Route) -> None:
    """Reject stale prose, preserve its receipt, and accept a clean terminal-only retry."""
    load, state = isolated_report
    load()
    stale, fresh = business_stream(), business_stream()
    text = fresh["frames"].pop(0)["delta"]
    for reply, body in ((stale, "{}"), (fresh, text)):
        reply["frames"][-1]["response"]["output"] = [
            dict(type="message", content=[dict(type="output_text", text=body)]),
        ]
    state["script"] = [stale, fresh]
    generate = service.deep_research_service.generate_report
    failed = generate("600519", "fixture", dims=["business"])
    assert failed["status"] != "success" and not service._report_cache
    record, = failed["model_usage"]["attempt_records"]
    assert record["status"] != "ok" and record["usage_record_id"]
    assert generate("600519", "fixture", dims=["business"])["status"] == "success"
    assert generate("600519", "fixture", dims=["business"])["cache_hit"] and state["count"] == 2
