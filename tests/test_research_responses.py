"""Dedicated Responses requests through the real admission, HTTP and audit path."""

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from src.config import Config
from tests.test_llm_native_transport import provider as provider
from tests.test_report_native_direct_calls import config_guard as config_guard


Route = tuple[Callable[..., Config], dict[str, Any]]


@pytest.fixture
def route(provider: tuple[str, dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config_guard: None) -> Route:
    """Load an isolated YAML via the normal configuration and database path."""
    base, state = provider
    path = tmp_path / "dedicated.yaml"
    params = dict(model="openai/openai/test", api_key="os.environ/TEST_RESEARCH_KEY",
                  api_base=base, api_surface="responses")
    monkeypatch.setenv("TEST_RESEARCH_KEY", "test-key")
    monkeypatch.setenv("DEEP_RESEARCH_LITELLM_CONFIG", str(path))
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("ENV_FILE", "/dev/null")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")

    def load(**overrides: Any) -> Config:
        """Reload a fresh deployment snapshot."""
        path.write_text(json.dumps({"model_list": [
            {"model_name": "dedicated", "litellm_params": {**params, **overrides}}
        ]}))
        Config.reset_instance()
        return Config.get_instance()

    return load, state


DELTA = {"type": "response.output_text.delta", "delta": "hello"}
USAGE = {"input_tokens": 5, "output_tokens": 3, "input_tokens_details": {"cached_tokens": 2},
         "output_tokens_details": {"reasoning_tokens": 1}}


@pytest.mark.parametrize("effort", ["medium", "high"])
def test_wire_and_usage(route: Route, effort: str, tmp_path: Path) -> None:
    """Check actual HTTP requests and provider counters."""
    from src.llm.analysis_transport import generate_research_text, preflight_research_text
    from src.llm.attempt import last_attempt

    load, state = route
    config = load(**({"reasoning_effort": effort} if effort == "high" else {}))
    assert preflight_research_text(config) == effort
    assert state["count"] == 0
    state["script"].append(dict(mode="sse_then_drop", frames=[
        DELTA, {"type": "response.completed", "response": {"usage": USAGE}}
    ]))
    assert generate_research_text(config, "question", max_output_tokens=444) == "hello"
    request, = state["requests"]
    assert request["path"] == "/v1/responses"
    assert request["auth_values"] == ["Bearer test-key"]
    body = request["body"]
    assert body["model"] == "openai/test"
    assert body["reasoning"] == {"effort": effort}
    assert body["stream"] is True and body["store"] is False
    assert body["max_output_tokens"] == 444
    assert "question" in str(body["input"])
    assert not body.keys() & {"tools", "temperature", "stream_options", "top_p", "max_tokens"}
    assert last_attempt.get().usage_provided == USAGE
    with sqlite3.connect(tmp_path / "test.db") as db:
        assert db.execute("SELECT prompt_tokens, completion_tokens FROM llm_usage").fetchall() == [(5, 3)]


def test_no_overrides_or_global_routes(route: Route, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail before dispatch and keep the ordinary candidates unchanged."""
    from src.llm.analysis_transport import generate_research_text, preflight_research_text

    load, state = route
    for overrides in [
        dict(api_key="os.environ/MISSING_RESEARCH_TEST"), dict(api_surface="chat"),
        dict(api_base="https://example.org/v1/chat/completions"), dict(api_base="https://x/responses/responses"),
        dict(api_base="https://x?q=secret"), dict(api_base="invalid"), dict(model="openai/"), dict(model="openai/${MODEL}"),
        dict(reasoning_effort="none"), dict(store=True), dict(extra_body={"input": "replace"}),
        dict(allowed_openai_params=["temperature"]), dict(temperature=1), dict(max_output_tokens=2),
        dict(tools=[]), dict(stream=False), dict(base_url="https://example.org"),
    ]:
        config = load(**overrides)
        with pytest.raises(ValueError):
            preflight_research_text(config)
        with pytest.raises(ValueError):
            generate_research_text(config, "prompt", max_output_tokens=5)
    config = load()
    with pytest.raises(TypeError):
        generate_research_text(config, "prompt", max_output_tokens=5, extra_body={"model": "other"})
    path = tmp_path / "dedicated.yaml"
    item = json.loads(path.read_text())["model_list"][0]
    for value in ("bad: [", "[]", json.dumps({"model_list": [item, item]})):
        path.write_text(value)
        with pytest.raises(ValueError):
            preflight_research_text(Config._load_from_env())
    path.unlink()
    with pytest.raises(ValueError):
        preflight_research_text(Config._load_from_env())
    assert preflight_research_text(config) == "medium"
    assert Config.reload_for_scheduler().research_deployments is None
    monkeypatch.delenv("DEEP_RESEARCH_LITELLM_CONFIG")
    baseline = Config._load_from_env()
    assert baseline.research_deployments is None
    for key in ("litellm_model", "litellm_fallback_models", "llm_model_list"):
        assert getattr(baseline, key) == getattr(config, key)
    assert state["count"] == 0


@pytest.mark.parametrize("case", ["failed", "partial", "incomplete", "drop", "http", "invalid", "empty"])
def test_error_receipts(route: Route, case: str, tmp_path: Path) -> None:
    """Verify failure accounting and zero retries after delivery."""
    from src.llm import native_transport as local
    from src.llm.analysis_transport import generate_research_text
    from src.llm.attempt import last_attempt

    load, state = route
    config = load(reasoning_effort="high")
    usage = {"input_tokens": 0, "private": "discard"}
    failure = {"type": "response.failed", "response": {
        "error": {"code": "rate_limit_exceeded", "message": "rate limit exceeded"}, "usage": usage,
    }}
    frames = {
        "failed": [failure],
        "partial": [DELTA, failure],
        "drop": [DELTA, {"usage": usage}],
        "invalid": [{"usage": usage}, {"type": "response.output_text.delta", "delta": 42}],
        "empty": [{"type": "response.completed", "usage": usage}],
        "incomplete": [DELTA, {"type": "response.incomplete", "usage": usage}],
    }
    state["script"].append(
        dict(mode="status", code=400, payload={"error": {"message": "unsupported reasoning_effort"}, "usage": usage})
        if case == "http" else dict(mode="sse_then_drop", frames=frames[case])
    )
    with pytest.raises(local.NativeTransportError) as exc:
        generate_research_text(config, "question", max_output_tokens=444)
    if case == "failed":
        assert isinstance(exc.value, local.NativeRateLimitError)
        assert exc.value.status_code == 200
    if case in ("drop", "partial"):
        assert isinstance(exc.value, local.NativePartialDeliveryError)
    assert state["count"] == 1
    attempt = last_attempt.get()
    assert attempt.outbound and attempt.status != "ok"
    assert attempt.usage_provided == {"input_tokens": 0}
    with sqlite3.connect(tmp_path / "test.db") as db:
        row, = db.execute("SELECT provider_usage_json FROM llm_usage").fetchall()
        assert json.loads(row[0]) == {"input_tokens": 0}


@pytest.mark.parametrize("stop", [True, False])
def test_stalled_stream_releases_slot(route: Route, stop: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prove cancellation and timeout both return capacity."""
    import threading
    from src.llm import concurrency, native_transport as local
    from src.llm.analysis_transport import generate_research_text
    from src.llm.attempt import last_attempt

    load, state = route
    config = load()
    config.llm_stream_first_chunk_timeout = 1
    slots = threading.BoundedSemaphore(1)
    monkeypatch.setattr(concurrency, "_slots", slots)
    state["script"].append(dict(mode="drip", for_seconds=4))
    with local.stream_stop_probe_scope(lambda: stop and bool(state["count"])):
        with pytest.raises(local.NativeStreamStopRequested if stop else local.NativeTimeoutError):
            generate_research_text(config, "question", max_output_tokens=16)
    assert state["count"] == 1
    assert slots.acquire(blocking=False)
    assert last_attempt.get().usage_record_id is None


def test_no_reported_usage(route: Route) -> None:
    """Do not invent a usage record when the provider omitted it."""
    from src.llm.analysis_transport import generate_research_text
    from src.llm.attempt import last_attempt

    load, state = route
    state["script"].append(dict(mode="sse_then_drop", frames=[DELTA, {"type": "response.completed"}]))
    assert generate_research_text(load(), "question", max_output_tokens=16) == "hello"
    assert last_attempt.get().usage_presence == "absent"
    assert last_attempt.get().usage_record_id is None


def test_ambiguous_yaml_and_endpoints(route: Route, tmp_path: Path) -> None:
    """Reject conflicting configuration without changing the ordinary YAML loader."""
    from src.llm.analysis_transport import preflight_research_text

    load, state = route
    for suffix in ("messages", "completions", "chat", "../responses", "responses/responses"):
        with pytest.raises(ValueError):
            preflight_research_text(load(api_base=f"https://example.org/v1/{suffix}"))
    load()
    path = tmp_path / "dedicated.yaml"
    path.write_text(path.read_text().replace('"model":', '"api_base":"https://other.example/v1","model":'))
    with pytest.raises(ValueError):
        preflight_research_text(Config._load_from_env())
    path.write_text("model_list: [null]")
    with pytest.raises(AttributeError):
        Config._parse_litellm_yaml(str(path))
    assert state["count"] == 0


@pytest.mark.parametrize("failed", [False, True])
def test_split_usage(route: Route, failed: bool, tmp_path: Path) -> None:
    """Partial receipts complement each other and an empty terminal cannot erase earlier counts."""
    from src.llm.analysis_transport import generate_research_text
    from src.llm.attempt import last_attempt
    from src.llm.native_transport import NativeTransportError

    load, state = route
    state["script"].append(dict(mode="sse_then_drop", frames=[
        DELTA, {"usage": {"input_tokens": 7}},
        {"usage": {"output_tokens": 2}, "response": {"usage": {"output_tokens": 9}}},
        {"type": "response.failed" if failed else "response.completed", "response": {"usage": {}}},
    ]))
    config = load()
    if failed:
        with pytest.raises(NativeTransportError):
            generate_research_text(config, "question", max_output_tokens=32)
    else:
        assert generate_research_text(config, "question", max_output_tokens=32) == "hello"
    expected = {"input_tokens": 7, "output_tokens": 2}
    assert last_attempt.get().usage_provided == expected
    with sqlite3.connect(tmp_path / "test.db") as db:
        row, = db.execute("SELECT provider_usage_json FROM llm_usage").fetchall()
        assert json.loads(row[0]) == expected


def test_stopped_before_send(route: Route) -> None:
    """An attempt stopped before admission has neither a request nor a usage record."""
    from src.llm import native_transport as local
    from src.llm.analysis_transport import generate_research_text
    from src.llm.attempt import ModelAttempt, attempt_collector

    load, state = route
    attempts: list[ModelAttempt] = []
    token = attempt_collector.set(attempts)
    try:
        with local.stream_stop_probe_scope(lambda: True), pytest.raises(local.NativeStreamStopRequested):
            generate_research_text(load(), "question", max_output_tokens=16)
    finally:
        attempt_collector.reset(token)
    attempt, = attempts
    assert not attempt.outbound and attempt.usage_record_id is None
    assert state["count"] == 0


def test_routes_cli(route: Route, tmp_path: Path) -> None:
    """Run the actual offline CLI against a valid and a broken deployment."""
    import os
    import subprocess
    import sys

    load, state = route
    load(reasoning_effort="high")
    cmd = [sys.executable, "scripts/check_tool_deps.py", "--routes", "--json"]
    # --routes checks every configured role. Only pass the fixture's routes to
    # the subprocess, even when the invoking shell has a separate model setup.
    env = {key: os.environ[key] for key in (
        "PATH", "HOME", "LANG", "TMPDIR", "ENV_FILE", "DATABASE_PATH",
        "DEEP_RESEARCH_LITELLM_CONFIG", "TEST_RESEARCH_KEY",
    ) if key in os.environ}
    valid = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=45)
    assert valid.returncode == 0
    assert json.loads(valid.stdout)["research_responses"] == "high"
    assert "test-key" not in valid.stdout + valid.stderr
    (tmp_path / "dedicated.yaml").write_text("model_list: [test-key")
    bad = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=45)
    assert bad.returncode != 0 and "DEEP_RESEARCH_LITELLM_CONFIG" in bad.stderr
    assert "test-key" not in bad.stdout + bad.stderr
    assert state["count"] == 0


def test_settings_reload_rejects_invalid_deployment(route: Route, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the settings save/reload boundary without writing the project environment."""
    from src.core.config_manager import ConfigManager
    from src.llm.analysis_transport import preflight_research_text
    from src.services.system_config_service import ConfigValidationError, SystemConfigService

    load, state = route
    load(reasoning_effort="high")
    env = tmp_path / "settings.env"
    env.write_text("STOCK_LIST=600519\n")
    monkeypatch.setenv("ENV_FILE", str(env))
    manager = ConfigManager(env_path=env)
    settings = SystemConfigService(manager=manager)
    key = "DEEP_RESEARCH_LITELLM_CONFIG"
    items = [{"key": key, "value": str(tmp_path / "dedicated.yaml")}]
    assert not settings.validate(items + [{"key": "TEST_RESEARCH_KEY", "value": ""}])["valid"]
    saved = settings.update(manager.get_config_version(), items, reload_now=True)
    assert saved["reload_triggered"] and preflight_research_text(Config.get_instance()) == "high"
    original = env.read_bytes()
    with pytest.raises(ConfigValidationError):
        settings.update(manager.get_config_version(), [{"key": "TEST_RESEARCH_KEY", "value": ""}])
    (tmp_path / "dedicated.yaml").write_text("model_list: []")
    with pytest.raises(ConfigValidationError):
        settings.update(manager.get_config_version(), items, reload_now=True)
    assert env.read_bytes() == original and state["count"] == 0
    assert preflight_research_text(Config.get_instance()) == "high"
    unrelated = settings.update(manager.get_config_version(), [{"key": "LOG_LEVEL", "value": "INFO"}])
    assert unrelated["success"] and any(key in message for message in unrelated["warnings"])
    with pytest.raises(ValueError):
        preflight_research_text(Config.get_instance())


@pytest.mark.parametrize("status", [200, 429])
@pytest.mark.parametrize("size", [0, 70000])
def test_nested_error_receipt(route: Route, tmp_path: Path, status: int, size: int) -> None:
    """The bounded JSON error path and SSE observer must preserve the same reported counters."""
    from src.llm.analysis_transport import generate_research_text
    from src.llm.attempt import last_attempt
    from src.llm.native_transport import NativeRateLimitError

    load, state = route
    config = load()
    for field in ("response", "error"):
        payload: dict[str, Any] = {
            "error": {"code": "rate_limit_exceeded", "message": "limited"}, "padding": "x" * size,
        }
        if field == "response":
            payload.update(choices=[], usage={"total_tokens": 8})
        else:
            payload.update(choices=None)
        payload.setdefault(field, {})["usage"] = {**USAGE, "private": "discard"}
        state["script"].append(dict(mode="status", code=status, payload=payload))
        with pytest.raises(NativeRateLimitError):
            generate_research_text(config, "test", max_output_tokens=32)
        assert last_attempt.get().usage_provided == (dict(USAGE, total_tokens=8) if field == "response" else USAGE)
        assert last_attempt.get().usage_record_id
    assert state["count"] == 2
    with sqlite3.connect(tmp_path / "test.db") as db:
        rows = db.execute("SELECT provider_usage_json FROM llm_usage").fetchall()
        assert [json.loads(row[0]) for row in rows] == [dict(USAGE, total_tokens=8), USAGE]


def test_reserved_alias_is_rejected(route: Route) -> None:
    """Internal failure marker must never become a billable deployment alias."""
    from src.llm.analysis_transport import generate_research_text, preflight_research_text

    load, state = route
    config = load()
    config.research_deployments[0]["model_name"] = "error"
    with pytest.raises(ValueError):
        preflight_research_text(config)
    with pytest.raises(ValueError):
        generate_research_text(config, "test", max_output_tokens=32)
    assert state["count"] == 0
