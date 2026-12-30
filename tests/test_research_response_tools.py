"""Exercise the official exploration loop against a local Responses server."""
import json
from pathlib import Path
from typing import Any

import pytest

from src.agent.runner import run_agent_loop
from src.agent.tools.registry import ToolDefinition, ToolParameter, ToolRegistry
from tests.test_research_responses import (
    Route, config_guard as config_guard, provider as provider, route as route,
)


def call(cid: str, ref: str) -> dict[str, Any]:
    """One provider function item."""
    return dict(type="function_call", id="item_" + cid, call_id=cid,
                name="lookup", arguments=json.dumps({"ref": ref}))


def reasoning(index: int) -> dict[str, Any]:
    """Synthetic ciphertext, never a real provider receipt."""
    return dict(type="reasoning", id=f"r{index}", encrypted_content=f"opaque-{index}", summary=[])


def turn(*items: dict[str, Any], frames: tuple[dict[str, Any], ...] = ()) -> dict[str, Any]:
    """Complete a tool or text turn with a reported total."""
    events = list(frames)
    if not items:
        events.append({"type": "response.output_text.delta", "delta": '{"ok":true}'})
    events.append({"type": "response.completed", "response": {
        "output": list(items), "usage": {"input_tokens": 4, "output_tokens": 3, "total_tokens": 7},
    }})
    return dict(mode="sse_then_drop", frames=events)


def registry(seen: list[str]) -> ToolRegistry:
    """Authorize one read-only fixture tool."""
    tools = ToolRegistry()

    def lookup(ref: str) -> str:
        """Return only the fixture reference."""
        seen.append(ref)
        return "value-" + ref

    tools.register(ToolDefinition("lookup", "read", [ToolParameter("ref", "string", "ref")], lookup))
    return tools


def test_ordered_playback(route: Route, caplog: pytest.LogCaptureFixture) -> None:
    """Terminal-only reasoning must interleave with calls and stay out of public traces."""
    from src.agent.deep_research.responses import ResponsesExploration

    load, state = route
    seen: list[str] = []
    state["script"] = [turn(reasoning(1), call("a", "D"), reasoning(2), call("b", "R"), frames=(
        dict(type="response.output_item.added", output_index=0, item=dict(reasoning(1), encrypted_content="initial")),
        dict(type="response.output_item.done", output_index=0, item=dict(reasoning(1), encrypted_content="updated")),
    )), turn()]
    result = run_agent_loop(messages=[dict(role="user", content="start")], tool_registry=registry(seen),
                            llm_adapter=ResponsesExploration(load(), max_output_tokens=512))
    assert result.success and sorted(seen) == ["D", "R"]
    assert "opaque-" not in repr(result) + caplog.text
    first, second = [r["body"] for r in state["requests"]]
    assert first["tools"][0]["name"] == "lookup"
    assert first["reasoning"] == {"effort": "medium"}
    replay = second["input"][1:]
    assert [item["type"] for item in replay] == [
        "reasoning", "function_call", "reasoning", "function_call", "function_call_output", "function_call_output",
    ]
    assert replay[0] == reasoning(1) and replay[2] == reasoning(2)
    assert [(item["call_id"], item["output"]) for item in replay[-2:]] == [("a", "value-D"), ("b", "value-R")]


def test_out_of_order_deltas(route: Route) -> None:
    """Reversed argument fragments complete without reasoning and keep their own results."""
    from src.agent.deep_research.responses import ResponsesExploration

    load, state = route
    seen: list[str] = []
    items = [call("a", "D"), call("b", "R")]
    frames = [dict(type="response.output_item.added", output_index=i, item=dict(item, arguments=""))
              for i, item in enumerate(items)]
    for index in (1, 0):
        item = items[index]
        for part in (item["arguments"][:4], item["arguments"][4:]):
            frames.append(dict(type="response.function_call_arguments.delta", output_index=index,
                               item_id=item["id"], delta=part))
    state["script"] = [turn(*items, frames=tuple(frames)), turn()]
    result = run_agent_loop(messages=[dict(role="user", content="start")], tool_registry=registry(seen),
                            llm_adapter=ResponsesExploration(load(), max_output_tokens=512))
    assert result.success and sorted(seen) == ["D", "R"]
    replay = state["requests"][1]["body"]["input"][1:]
    assert [item["call_id"] for item in replay] == ["a", "b", "a", "b"]
    assert [item["output"] for item in replay[-2:]] == ["value-D", "value-R"]


@pytest.mark.parametrize("bad", [
    call("a", "B"), call("b", "A"), dict(call("b", "B"), status="incomplete"), dict(call("b", "B"), arguments="{"), dict(call("b", "B"), arguments="[]"),
    dict(call("b", "B"), arguments='{"ref":1}'), dict(call("b", "B"), arguments='{"wrong":"x"}'),
    dict(call("b", "B"), name="other"), dict(call("b", "B"), call_id=""),
])
def test_invalid_batch(route: Route, bad: dict[str, Any]) -> None:
    """Even a valid sibling must not execute in an invalid batch."""
    from src.agent.deep_research.responses import ResponsesExploration
    from src.llm.attempt import last_attempt

    load, state = route
    seen: list[str] = []
    state["script"] = [turn(call("a", "A"), bad)]
    result = run_agent_loop(messages=[dict(role="user", content="start")], tool_registry=registry(seen),
                            llm_adapter=ResponsesExploration(load(), max_output_tokens=512))
    assert not result.success and not seen and state["count"] == 1
    assert last_attempt.get().status != "ok" and last_attempt.get().usage_record_id


@pytest.mark.parametrize("mode", ["drop", "incomplete", "limited", "repeat"])
def test_no_replay(route: Route, mode: str, tmp_path: Path) -> None:
    """Audit the real requests and never repeat a successful tool on a failed continuation."""
    import sqlite3
    from src.agent.deep_research.responses import ResponsesExploration
    from src.llm.attempt import ModelAttempt, attempt_collector

    load, state = route
    seen: list[str] = []
    partial = dict(type="response.output_item.added", output_index=0, item=dict(call("a", "D"), arguments="{"),
                   usage={"input_tokens": 5})
    failed = dict(type="response.failed", response={"error": {"code": "rate_limit_exceeded",
                  "message": "rate limit exceeded"}, "usage": {"input_tokens": 5}})
    scripts = {
        "drop": [dict(mode="sse_then_drop", frames=[partial])],
        "incomplete": [dict(mode="sse_then_drop", frames=[partial, dict(type="response.incomplete")])],
        "limited": [turn(call("a", "D")), dict(mode="sse_then_drop", frames=[failed])],
        "repeat": [turn(call("a", "D")), turn(call("a", "D"))],
    }
    state["script"] = scripts[mode]
    attempts: list[ModelAttempt] = []
    token = attempt_collector.set(attempts)
    try:
        result = run_agent_loop(messages=[dict(role="user", content="start")], tool_registry=registry(seen),
                                llm_adapter=ResponsesExploration(load(), max_output_tokens=512))
    finally:
        attempt_collector.reset(token)
    assert not result.success
    assert seen == (["D"] if mode in ("limited", "repeat") else [])
    assert len(attempts) == state["count"] == len(seen) + 1
    assert all(a.outbound for a in attempts) and attempts[-1].status != "ok"
    if mode == "limited":
        assert attempts[-1].status == "rejected"
    with sqlite3.connect(tmp_path / "test.db") as db:
        assert db.execute("SELECT id FROM llm_usage ORDER BY id").fetchall() == [
            (a.usage_record_id,) for a in attempts
        ]


@pytest.mark.parametrize("change", ["account", "endpoint", "effort", "session", "task", "duplicate_result", "changed_prompt", "changed_call"])
def test_private_scope(route: Route, change: str) -> None:
    """Private data is neither returned nor replayable after a scope or history change."""
    from src.agent.deep_research.responses import ResponsesExploration
    from src.core.research_run import ResearchRun, current_research

    load, state = route
    state["script"] = [turn(reasoning(1), call("a", "D")), turn()]
    config = load()
    adapter = ResponsesExploration(config, max_output_tokens=512)
    history: list[dict[str, Any]] = [dict(role="user", content="start")]
    first = run_agent_loop(messages=history, tool_registry=registry([]), llm_adapter=adapter, max_steps=1)
    assert "opaque-" not in repr(first)
    if change == "session":
        history = list(history)
    elif change == "account":
        config.research_deployments[0]["litellm_params"]["api_key"] = "different-key"
    elif change == "effort":
        config.research_deployments[0]["litellm_params"]["reasoning_effort"] = "high"
    elif change == "endpoint":
        config.research_deployments[0]["litellm_params"]["api_base"] += "/other"
    elif change == "changed_prompt":
        history[0]["content"] = "another conversation"
    elif change == "changed_call":
        history[1]["tool_calls"][0]["arguments"]["ref"] = "different"
    elif change == "duplicate_result":
        history.append(history[-1])
    token = current_research.set(ResearchRun(30) if change == "task" else current_research.get())
    try:
        second = run_agent_loop(messages=history, tool_registry=registry([]), llm_adapter=adapter, max_steps=1)
        assert not second.success and state["count"] == 1
    finally:
        current_research.reset(token)


@pytest.mark.parametrize("before", [True, False])
def test_tool_stop(route: Route, before: bool) -> None:
    """Stop after model delivery or inside the tool. Neither case may send a follow-up."""
    from src.agent.deep_research.responses import ResponsesExploration
    from src.core.research_run import ResearchRun, ResearchStopped, current_research
    from src.llm.attempt import ModelAttempt, attempt_collector

    load, state = route
    state["script"] = [turn(call("a", "D")), turn()]
    run = ResearchRun(30)
    seen: list[str] = []
    tools = registry(seen)

    def stop_after(ref: str) -> str:
        """Signal cancellation after the one permitted read."""
        seen.append(ref)
        run.stop("cancelled")
        return ref

    def progress(event: dict[str, Any]) -> None:
        """Signal cancellation just before tool dispatch."""
        if before and event.get("type") == "tool_start":
            run.stop("cancelled")

    tools.get("lookup").handler = stop_after
    attempts: list[ModelAttempt] = []
    scope = attempt_collector.set(attempts)
    token = current_research.set(run)
    try:
        result = run_agent_loop(messages=[dict(role="user", content="start")], tool_registry=tools,
                                progress_callback=progress, llm_adapter=ResponsesExploration(load(), max_output_tokens=512))
        assert not result.success
    except ResearchStopped:
        assert run.stop_reason == "cancelled"
    finally:
        current_research.reset(token)
        attempt_collector.reset(scope)
    assert seen == ([] if before else ["D"])
    assert state["count"] == len(attempts) == 1 and attempts[0].usage_record_id


def test_formal_exploration(route: Route, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the real dimension loop with a frozen one-tool registry and a no-tool follow-up."""
    from src.agent.deep_research import explore_agents
    from src.agent.deep_research.responses import ResponsesExploration

    load, state = route
    seen: list[str] = []
    monkeypatch.setattr(explore_agents, "_registry_source", lambda: registry(seen))
    state["script"] = [
        turn(reasoning(1), reasoning(2), call("a", "D45")),
        turn(reasoning(3), call("b", "R37")), turn(), turn(),
    ]
    adapter = ResponsesExploration(load(reasoning_effort="high"), max_output_tokens=1024)
    result = explore_agents._run_explore("fixture", {"lookup"}, "start", adapter, max_steps=3, retry=0)
    assert result["ok"] and result["data"] == {"ok": True}
    assert adapter._history is not None
    adapter._history.extend([dict(role="assistant", content='{"ok":true}'), dict(role="user", content="follow")])
    follow = run_agent_loop(messages=adapter._history, tool_registry=ToolRegistry(), llm_adapter=adapter, max_steps=1)
    assert follow.success and seen == ["D45", "R37"]
    assert "opaque-" not in repr((result, follow))
    assert len(state["requests"]) == 4
    for idx, request in enumerate(state["requests"]):
        body = request["body"]
        assert body["store"] is False and body["reasoning"] == {"effort": "high"}
        assert bool(body.get("tools")) == (idx < 2)
        assert [item for item in body["input"] if item.get("type") == "reasoning"] == [
            reasoning(i + 1) for i in range((0, 2, 3, 3)[idx])
        ]


@pytest.mark.parametrize("case", [
    "missing", "replaced", "delta_id", "done_args", "done_id", "duplicate_key", "missing_args", "duplicate_item",
])
def test_conflicting_events(route: Route, case: str) -> None:
    """Never execute provisional, ambiguously linked or superseded function items."""
    from src.agent.deep_research.responses import ResponsesExploration

    load, state = route
    seen: list[str] = []
    a, b = call("a", "A"), call("b", "B")
    added = dict(type="response.output_item.added", output_index=0, item=dict(a, status="in_progress"))
    delta = dict(type="response.function_call_arguments.delta", output_index=0, item_id=b["id"], delta=a["arguments"])
    done = dict(type="response.function_call_arguments.done", output_index=0, item_id=a["id"], arguments=b["arguments"])
    script = {
        "missing": turn(frames=(added,)),
        "replaced": turn(dict(type="message"), frames=(added,)),
        "delta_id": turn(a, frames=(dict(added, item=dict(a, arguments="")), delta)),
        "done_args": turn(a, frames=(added, done)),
        "done_id": turn(a, frames=(added, dict(done, item_id=b["id"], arguments=a["arguments"]))),
        "duplicate_key": turn(dict(a, arguments='{"ref":"A","ref":"B"}')),
        "missing_args": turn(dict(a, arguments=""), frames=(added,)),
        "duplicate_item": turn(a, dict(b, id=a["id"])),
    }[case]
    state["script"] = [script, turn()]
    result = run_agent_loop(messages=[dict(role="user", content="start")], tool_registry=registry(seen),
                            llm_adapter=ResponsesExploration(load(), max_output_tokens=512))
    assert not result.success and not seen and state["count"] == 1


@pytest.mark.parametrize("mode", ["early_item", "early_call", "conflict", "late", "unbound"])
def test_unlinked_arguments(route: Route, mode: str) -> None:
    """Allow early fragments linked later by ID, but not conflicting or stale fragments."""
    from src.agent.deep_research.responses import ResponsesExploration

    load, state = route
    seen: list[str] = []
    item = call("a", "D")
    fragment = dict(type="response.function_call_arguments.delta", delta=item["arguments"])
    if mode == "early_call":
        fragment.update(call_id="a")
    else:
        fragment.update(item_id="other" if mode == "unbound" else item["id"])
    if mode == "conflict":
        fragment.update(output_index=0, delta=call("a", "R")["arguments"])
    events = [fragment]
    if mode == "late":
        events.insert(0, dict(type="response.output_item.done", output_index=0, item=item))
    state["script"] = [turn(item, frames=tuple(events)), turn()]
    result = run_agent_loop(messages=[dict(role="user", content="start")], tool_registry=registry(seen),
                            llm_adapter=ResponsesExploration(load(), max_output_tokens=512))
    allowed = mode.startswith("early")
    assert result.success is allowed
    assert seen == (["D"] if allowed else [])
    assert state["count"] == (2 if allowed else 1)


def test_conflicting_effort_blocks_tool(route: Route) -> None:
    """An early downgrade cannot be undone by a matching terminal echo."""
    from src.agent.deep_research.responses import ResponsesExploration
    from src.llm.attempt import last_attempt

    load, state = route
    seen: list[str] = []
    reply = turn(call("a", "D"), frames=(
        {"type": "response.created", "response": {"reasoning": {"effort": "medium"}}},
    ))
    reply["frames"][-1]["response"]["reasoning"] = {"effort": "high"}
    state["script"] = [reply]
    adapter = ResponsesExploration(load(reasoning_effort="high"), max_output_tokens=512)
    result = run_agent_loop(messages=[dict(role="user", content="start")], tool_registry=registry(seen),
                            llm_adapter=adapter, max_steps=2)
    assert not result.success and not seen and state["count"] == 1
    assert last_attempt.get().effort_echo == "mismatch" and last_attempt.get().usage_record_id


@pytest.mark.parametrize("status", [401, 403, "invalid_api_key", "403", "waf"])
def test_unauthorized_effort(route: Route, status: int | str) -> None:
    """Reject high without crossing accounts or retrying at a lower effort."""
    from src.agent.deep_research import explore_agents
    from src.agent.deep_research.responses import ResponsesExploration
    from src.llm.attempt import last_attempt

    load, state = route
    if status == "waf":
        state["script"] = [dict(mode="status", code=403, content_type="text/html", payload=b"<html>blocked</html>")]
    elif isinstance(status, str):
        state["script"] = [dict(mode="sse_then_drop", frames=[
            {"type": "response.failed", "response": {"error": {"code": status, "message": "denied"}}},
        ])]
    else:
        state["script"] = [dict(mode="status", code=status)]
    adapter = ResponsesExploration(load(reasoning_effort="high"), max_output_tokens=512)
    result = explore_agents._run_explore("fixture", set(), "start", adapter, max_steps=1)
    assert not result["ok"] and state["count"] == 1
    assert ("授权" in result["error"]) == (status != "waf")
    assert last_attempt.get().status == ("provider_error" if status == "waf" else "rejected")


@pytest.mark.parametrize("case", ["refusal_delta", "refusal_terminal", "stale", "conflict", "duplicate", "added"])
def test_terminal_reconciliation_before_tools(route: Route, case: str) -> None:
    """Do not execute a contradictory batch or replay provisional reasoning twice."""
    from src.agent.deep_research.responses import ResponsesExploration
    from src.llm.attempt import last_attempt

    load, state = route
    seen: list[str] = []
    item = reasoning(1)
    tool = call("a", "D")
    added = dict(type="response.output_item.added", item=item, output_index=0)
    refusal = dict(type="message", content=[dict(type="refusal", refusal="declined")])
    state["script"] = [{
        "refusal_delta": turn(tool, frames=(dict(type="response.refusal.delta", delta="declined"),)),
        "refusal_terminal": turn(refusal, tool),
        "stale": turn(tool, frames=(dict(added, type="response.output_item.done", output_index=1),)),
        "conflict": turn(item, tool, dict(item, encrypted_content="different")),
        "duplicate": turn(item, tool, item),
        "added": turn(dict(type="reasoning", id=item["id"]), tool, frames=(added,)),
    }[case], turn()]
    adapter = ResponsesExploration(load(), max_output_tokens=512)
    result = run_agent_loop(messages=[dict(role="user", content="start")], tool_registry=registry(seen),
                            llm_adapter=adapter, max_steps=2)
    assert last_attempt.get().usage_record_id
    if case in ("duplicate", "added"):
        assert result.success and seen == ["D"] and state["count"] == 2
        replay = state["requests"][1]["body"]["input"]
        assert [block for block in replay if block.get("type") == "reasoning"] == [item]
    else:
        assert not result.success and not seen and state["count"] == 1


@pytest.mark.parametrize("changed", [True, False])
def test_cross_round_reasoning_identity(route: Route, changed: bool) -> None:
    """A later tool round may repeat an ID only with the same ciphertext."""
    from src.agent.deep_research.responses import ResponsesExploration

    load, state = route
    seen: list[str] = []
    again = reasoning(1)
    if changed:
        again["encrypted_content"] = "conflict"
    state["script"] = [turn(reasoning(1), call("a", "A")), turn(again, call("b", "B")), turn()]
    adapter = ResponsesExploration(load(), max_output_tokens=512)
    result = run_agent_loop(messages=[dict(role="user", content="start")], tool_registry=registry(seen),
                            llm_adapter=adapter, max_steps=3)
    assert result.success != changed
    assert seen == (["A"] if changed else ["A", "B"])
    assert state["count"] == (2 if changed else 3)
    assert [b for b in state["requests"][-1]["body"]["input"] if b.get("type") == "reasoning"] == [reasoning(1)]


@pytest.mark.parametrize("case", ["text", "part", "message", "role", "truncated", "refusal", "consistent"])
def test_text_finality(route: Route, case: str) -> None:
    """A usage-only terminal must not erase an intermediate refusal, truncation or contradiction."""
    from src.agent.deep_research.responses import ReportResponses
    from src.llm.attempt import ENTRY_NARRATE, attempt_scope, last_attempt

    load, state = route
    reply = turn()
    frames = reply["frames"]
    part = dict(type="output_text", text="different")
    message = dict(type="message", content=[part])
    terminal = frames[-1]["response"]
    if case == "text":
        frames.insert(1, dict(type="response.output_text.done", text=part["text"]))
    elif case == "part":
        frames.insert(1, dict(type="response.content_part.done", part=part))
    elif case == "message":
        frames.insert(1, dict(type="response.output_item.done", item=message, output_index=0))
    elif case == "truncated":
        terminal["incomplete_details"] = {"reason": "max_output_tokens"}
    elif case == "refusal":
        terminal["output"] = [dict(type="refusal", refusal="declined")]
    else:
        part["text"] = frames[0]["delta"]
        terminal["output"] = [dict(message, role="assistant" if case == "consistent" else "user")]
    state["script"] = [reply]
    with attempt_scope(ENTRY_NARRATE, "test"):
        response = ReportResponses(load()).call_text([{"role": "user", "content": "test"}])
    assert (response.provider != "error") == (case == "consistent")
    assert last_attempt.get().usage_record_id and state["count"] == 1
