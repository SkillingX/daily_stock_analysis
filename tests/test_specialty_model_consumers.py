"""回环验证专项业务结果。流式发送与工具校验由 Agent 传输测试覆盖。"""

import json
from pathlib import Path
from typing import Any

import pytest

from tests import test_llm_native_transport as loopback

provider = loopback.provider


def _reply(content: dict[str, Any]) -> dict[str, Any]:
    return {
        "mode": "sse",
        "frames": [
            loopback._content_frame(json.dumps(content)),
            loopback._finish_frame(),
            loopback._usage_frame({"total_tokens": 5}),
        ],
    }


@pytest.mark.parametrize("failed", [False, True])
def test_scoring_consumes_agent_opinions_independently(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], failed: bool
) -> None:
    base, state = provider
    state["script"] = [
        {"mode": "status", "code": 503} if failed else _reply({"signal": "sell", "reasoning": "supply"}),
        _reply({"signal": "buy", "reasoning": "value"}),
    ]
    result = loopback.run_native(tmp_path, base, f"""
from src.services.research_scoring_service import ResearchScoringService
run = ResearchRun(30)
with run.bind():
    service = ResearchScoringService()
    raw = {{"existing": 1}}
    assert service.enrich_with_agent_analysis("600519", "样本", raw, use_llm=False) == raw
    data = service.enrich_with_agent_analysis("600519", "样本", raw)
    assert data["existing"] == 1
    assert data["value_signal"] == "buy" and data["value_agent_analysis"]["reasoning"] == "value"
    if {failed}:
        assert "supply_chain_signal" not in data and "supply_chain_agent_analysis" not in data
    else:
        assert data["supply_chain_signal"] == "sell" and data["supply_chain_agent_analysis"]["reasoning"] == "supply"
{loopback.print_attempts_expr()}""")
    assert result.returncode == 0, result.stdout + result.stderr
    rows = loopback.attempt_rows(result)
    assert state["count"] == len(rows) == 2
    assert rows[1]["usage_provided"]["total_tokens"] == 5


def test_supply_chain_tool_consumes_text_and_discloses_failure(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    state["script"] = [
        _reply({"positions": [{"subsegment": "sample", "market_share_pct": 33.0, "market_rank": 1}]}),
        {"mode": "status", "code": 503},
    ]
    result = loopback.run_native(tmp_path, base, """
from src.agent.tools import supply_chain_tools as tools
tools._fetch_real_stock_info = lambda ticker: {}
tools._fetch_real_realtime_quote = lambda ticker: {}
tools._get_v3_kb_retriever = lambda: None
run = ResearchRun(30)
with run.bind():
    analyze = tools.analyze_market_position_tool.handler
    result = analyze(ticker="600519", company="样本")
    assert result["positions"][0]["subsegment"] == "sample", result
    failure = analyze(ticker="600519", company="样本")
    assert failure["error"] and not failure["positions"], failure
    assert run.attempts[0].entry == "agent" and run.attempts[0].usage_record_id
""" + loopback.print_attempts_expr())
    assert result.returncode == 0, result.stdout + result.stderr
    assert state["count"] == 2 and loopback.attempt_rows(result)[0]["usage_provided"]["total_tokens"] == 5


def test_sector_skips_missing_facts_and_preserves_claim_references(
    tmp_path: Path, provider: tuple[str, dict[str, Any]]
) -> None:
    base, state = provider
    state["script"] = [
        _reply({"claims": [{"kind": "interpretation", "text": "政策构成催化", "evidence_refs": ["cat-1"]}]}),
        _reply({"claims": [{"kind": "interpretation", "text": "政策构成催化", "evidence_refs": ["cat-1"]}]}),
        {"mode": "status", "code": 503},
    ]
    result = loopback.run_native(tmp_path, base, """
from src.services.sector_analysis_service import ReportBudget, _synthesis_pillar
def synth(items):
    return _synthesis_pillar("样本", "600519", {}, {}, {}, {}, {"items": items},
                             budget=ReportBudget(30), subject_confirmed=True)
assert synth([])["status"] == "no_qualified_facts"
items = [{"evidence_id": "cat-1", "title": "行业新政策发布", "url": "https://example.org/1",
          "snippet": "新规落地", "source_domain": "example.org", "published_date": "2026-01-01"}]
result = synth(items)
assert result["status"] == "ok" and result["claims"][0]["evidence_refs"] == ["cat-1"], result
from src.llm.attempt import ENTRY_AGENT, attempt_scope
parent = ResearchRun(30)
with parent.bind(), attempt_scope(ENTRY_AGENT, "unrelated_parent"):
    linked = synth(items)
assert linked["status"] == "ok" and not parent.attempts
failure = synth(items)
assert failure["status"] == "model_error" and failure["gaps"] and not failure["claims"], failure
import sqlite3
from src.config import get_config
with sqlite3.connect(get_config().database_path) as db:
    rows = db.execute("select call_type, stock_code, normalized_total_tokens from llm_usage order by id").fetchall()
assert rows == [("sector_analysis", "600519", n) for n in [5, 5, None]], rows
""")
    assert result.returncode == 0, result.stdout + result.stderr
    assert state["count"] == 3
    assert all(r["body"]["stream"] and r["auth_values"] == ["Bearer fixture-key"] for r in state["requests"])


@pytest.mark.parametrize("quota", [True, False])
def test_scoring_audits_in_band_error_usage(
    tmp_path: Path, provider: tuple[str, dict[str, Any]], quota: bool
) -> None:
    base, state = provider
    backup = tmp_path / "backup.yaml"
    backup.write_text(
        "model_list:\n  - model_name: reserve\n    litellm_params:\n"
        f"      model: openai/alternate\n      api_base: {base}/reserve\n      api_key: reserve-key\n"
    )
    usage = {"total_tokens": 7}
    payload = (
        {"error": {"code": "insufficient_quota"}, "choices": [{"usage": usage}]}
        if quota else {"error": {"code": "unavailable"}, "usage": usage}
    )
    state["script"] = [
        {"mode": "status", "code": 200, "payload": payload},
        {"content": '{"chain_position":"上游"}', "usage": {"total_tokens": 5}},
    ]
    result = loopback.run_native(tmp_path, base, f"""
import sqlite3
from src.config import get_config
from src.services.research_scoring_service import ResearchScoringService
run = ResearchRun(30)
with run.bind():
    result = ResearchScoringService().extract_supply_chain_from_llm("600519", "样本", "基本面文本" * 30)
assert result == ({{"chain_position": "上游"}} if {quota} else {{}}), result
expected = [7, 5] if {quota} else [7]
assert [a.usage_provided for a in run.attempts] == [{{"total_tokens": n}} for n in expected], run.attempts
with sqlite3.connect(get_config().database_path) as db:
    rows = db.execute("SELECT id, total_tokens FROM llm_usage ORDER BY id").fetchall()
assert rows == [(a.usage_record_id, n) for a, n in zip(run.attempts, expected)], rows
""", extra_env={"LLM_QUOTA_FALLBACK_CONFIG": str(backup)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert [r["body"]["model"] for r in state["requests"]] == (["fixture", "alternate"] if quota else ["fixture"])
