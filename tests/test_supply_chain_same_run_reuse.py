# -*- coding: utf-8 -*-
"""#139 回归：同一次内嵌长线分析复用同一份产业链取数。

派发边界为 ``supply_chain_data_service.native_completion_text``（按 model + prompt
识别同一次基础推断）。仅覆盖同轮复用契约：
- 评分回填与展示各消费一次取数时，基础推断从 2 次降为 1 次；
- 推断异常 / 解析空时，展示按原路径再次取数恢复；
- 结构化评分输入保留优先级，展示仍取自己的基础数据；
- 两次独立分析各自取数，不跨轮复用；
- Serenity 版本链接与独立占位补查不受复用影响。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import pytest

import src.services.supply_chain_data_service as scs
from src.services import research_framework_integration as rf
from src.services.research_scoring_service import ResearchScoringService

_FULL_BODY: Dict[str, Any] = {
    "company_position": "产业链上游核心环节",
    "upstream": ["供应商A"],
    "downstream": ["用户B"],
    "chokepoints": [{"type": "技术", "description": "制程瓶颈"}],
    "us_china_chain": {"role": "供应商", "sanction_risk": "低", "dual_chain_impact": "可替代"},
    "industry_drivers": ["制造升级"],
}

_PARTIAL_KB: Dict[str, Any] = {
    "company_position": "产业链中游核心",
    "upstream": ["知识库"],
    "downstream": [],
}


def _result(**extra: Any) -> SimpleNamespace:
    base = dict(
        code="600519",
        name="贵州茅台",
        sentiment_score=62,
        market_sentiment="",
        operation_advice="持有",
        analysis_summary="",
        fundamental_analysis="测试输入包含完整的上游材料、下游需求、产能和制造信息。" * 4,
    )
    base.update(extra)
    return SimpleNamespace(**base)


class _Boundary:
    """可控供应商派发边界：记录 (model, prompt) 并按脚本回放。"""

    def __init__(self, script: List[Any]) -> None:
        self.script = list(script)
        self.calls: List[Tuple[str, str]] = []

    def __call__(self, plan: Any, kwargs: Dict[str, Any], **options: Any) -> str:
        self.calls.append((kwargs["model"], kwargs["messages"][-1]["content"]))
        step = self.script.pop(0) if self.script else _FULL_BODY
        if isinstance(step, Exception):
            raise step
        return step if isinstance(step, str) else json.dumps(step)

    @property
    def base_calls(self) -> List[Tuple[str, str]]:
        return [c for c in self.calls if c[1].startswith("从以下基本面分析文本中提取供应链信息")]


@pytest.fixture()
def scoring_capture(monkeypatch: pytest.MonkeyPatch) -> List[Dict[str, Any]]:
    captured: List[Dict[str, Any]] = []
    monkeypatch.setattr(ResearchScoringService, "__init__", lambda self: None)
    monkeypatch.setattr(
        ResearchScoringService,
        "process_with_p2_enrichment",
        lambda self, **kwargs: captured.append(kwargs.get("raw_data") or {})
        or {"framework_score": {"dimension_total": 50}, "bayesian_result": {"edge": 0.1}},
    )
    return captured


def _run(
    monkeypatch: pytest.MonkeyPatch,
    boundary: _Boundary,
    *,
    result: SimpleNamespace | None = None,
    knowledge_base: Dict[str, Any] | None = None,
    enrich_return: Dict[str, Any] | None = None,
    cached_report: Dict[str, Any] | None = None,
) -> Any:
    from src.config import Config

    cfg = Config(litellm_model="openai/fixture", openai_api_keys=["fixture-key"],
                 openai_base_url="https://fixture.example/v1")
    monkeypatch.setattr(scs, "get_config", lambda: cfg)
    monkeypatch.setattr(scs, "native_completion_text", boundary)
    monkeypatch.setattr(rf, "_get_cached_serenity_report", lambda code: dict(cached_report) if cached_report else None)
    monkeypatch.setattr(
        scs.SupplyChainDataService,
        "_fetch_from_knowledge_base",
        lambda self, code, name: dict(knowledge_base if knowledge_base is not None else _PARTIAL_KB),
    )
    if enrich_return is not None:
        monkeypatch.setattr(
            ResearchScoringService,
            "extract_supply_chain_from_llm",
            lambda self, code, name, text: dict(enrich_return),
        )
    return rf.integrate_research_framework(result or _result(), {})


@pytest.mark.parametrize(
    "serenity_cache_hit", [False, True], ids=["cache-miss", "cache-hit"]
)
def test_same_run_reuses_single_base_inference(
    monkeypatch, scoring_capture, serenity_cache_hit
):
    """评分回填 + 展示共用一次取数：基础推断 2 -> 1，输入与展示字段不降级。"""
    cached_report = None
    if serenity_cache_hit:
        cached_report = {
            "id": "rpt-139",
            "md_path": "reports/serenity/600519.md",
            "created_at": "2026-12-01T00:00:00",
        }
    boundary = _Boundary([_FULL_BODY])
    result = _run(monkeypatch, boundary, knowledge_base={}, cached_report=cached_report)

    assert len(boundary.base_calls) == 1, boundary.calls
    # 评分回填来自同一次取数
    assert scoring_capture[0].get("chain_position") == "upstream"
    # 展示字段来自同一次取数
    sc = result.supply_chain
    assert sc["company_position"] == _FULL_BODY["company_position"]
    assert sc["upstream"] == _FULL_BODY["upstream"]
    assert "llm" in sc["data_sources"]
    if serenity_cache_hit:
        # 缓存命中路径同样复用同一次取数，并叠加报告字段
        assert sc["report_id"] == "rpt-139"
        assert sc["report_url"] == "reports/serenity/600519.md"
        assert sc["report_generated_at"] == "2026-12-01T00:00:00"
        assert "serenity" in sc["data_sources"]


def test_structured_scoring_input_keeps_priority(monkeypatch, scoring_capture):
    """可靠结构化评分输入时评分不回填、不触发共享取数；展示仍取自己的基础数据。"""
    boundary = _Boundary([_FULL_BODY])
    result = _run(
        monkeypatch,
        boundary,
        knowledge_base={},
        result=_result(
            six_dimension_inputs={"chain_position": "midstream", "moat_type": "license"}
        ),
    )
    assert len(boundary.base_calls) == 1  # 仅展示取数，与基线一致
    assert scoring_capture[0].get("chain_position") == "midstream"
    assert result.supply_chain["upstream"] == _FULL_BODY["upstream"]


def test_structured_input_incomplete_display_single_attempt(monkeypatch, scoring_capture):
    """结构化输入跳过回填后，展示首份结果不完整也只取数一次（不自我重试）。"""
    boundary = _Boundary([{"company_position": "产业链上游核心环节"}])
    result = _run(
        monkeypatch,
        boundary,
        knowledge_base=_PARTIAL_KB,
        result=_result(
            six_dimension_inputs={"chain_position": "midstream", "moat_type": "license"}
        ),
    )
    assert len(boundary.base_calls) == 1
    assert scoring_capture[0].get("chain_position") == "midstream"
    assert result.supply_chain["upstream"] == ["知识库"]


def test_partial_first_result_display_refetches(monkeypatch, scoring_capture):
    """首份推断非空但不完整（仅 company_position）：不满足复用，展示再次取数补齐。"""
    boundary = _Boundary([{"company_position": "产业链上游核心环节"}, _FULL_BODY])
    result = _run(
        monkeypatch, boundary, knowledge_base=_PARTIAL_KB
    )
    assert len(boundary.base_calls) == 2
    assert result.supply_chain["upstream"] == ["知识库"]
    assert result.supply_chain["downstream"] == _FULL_BODY["downstream"]


def test_first_provider_error_display_recovers(monkeypatch, scoring_capture):
    """首次推断异常但知识库有部分字段：评分用 KB 回填，展示按原路径再次取数恢复。"""
    boundary = _Boundary([RuntimeError("synthetic supplier error"), _FULL_BODY])
    result = _run(
        monkeypatch, boundary, knowledge_base=_PARTIAL_KB
    )
    assert len(boundary.base_calls) == 2
    assert scoring_capture[0].get("chain_position") == "midstream"
    assert result.supply_chain["upstream"] == ["知识库"]
    assert result.supply_chain["downstream"] == _FULL_BODY["downstream"]


def test_parse_empty_fields_display_refetches(monkeypatch, scoring_capture):
    """解析输出为空对象：评分用 KB 部分字段，展示再次取数补齐。"""
    boundary = _Boundary([{}, _FULL_BODY])
    result = _run(
        monkeypatch, boundary, knowledge_base=_PARTIAL_KB
    )
    assert len(boundary.base_calls) == 2
    assert scoring_capture[0].get("chain_position") == "midstream"
    assert result.supply_chain["upstream"] == ["知识库"]
    assert result.supply_chain["downstream"] == _FULL_BODY["downstream"]


@pytest.mark.parametrize(
    "first_reply,expect_calls,expected_sources",
    [
        # 空回复归一化后仅剩占位符：不记 llm 来源，复用门不放行，展示再次取数
        ({}, 2, ["knowledge_base"]),
        # 形态非空但全空心（["null"]）：按实际字段值判无证据，不被 KB 掩盖
        ({"upstream": ["null"]}, 2, ["knowledge_base"]),
        # 占位符子串形态（“待分析（暂无信息）”）：同样判无证据，触发展示再取数
        ({"upstream": ["待分析（暂无信息）"]}, 2, ["knowledge_base"]),
        # #139 类型错误反例：布尔 / 对象 / null 不得 str() 强转成
        # "True"/"{}" 假证据（无合法证据 + 完整 KB 形态）
        ({"upstream": [True]}, 2, ["knowledge_base"]),
        ({"us_china_chain": {"role": {}}}, 2, ["knowledge_base"]),
        ({"chokepoints": [{"type": None, "description": "制程瓶颈"}]}, 2, ["knowledge_base"]),
        # 供应商直接发送字符串 "{}"：与既有空数组字面量同判无证据
        ({"company_position": "{}"}, 2, ["knowledge_base"]),
        # 真实模型证据：记 llm 来源，KB 完整 + 证据成立时复用仍为 1 次
        (_FULL_BODY, 1, ["knowledge_base", "llm"]),
    ],
    ids=[
        "empty-reply-placeholder-only",
        "hollow-list-item-no-evidence",
        "placeholder-substring-no-evidence",
        "bool-list-no-evidence",
        "object-role-no-evidence",
        "null-chokepoint-type-no-evidence",
        "empty-object-string-no-evidence",
        "full-model-evidence",
    ],
)
def test_full_kb_placeholder_reply_not_reused(
    monkeypatch, scoring_capture, first_reply, expect_calls, expected_sources
):
    """完整 KB + 供应商首答空心/真实两种形态的来源与复用行为（#139 追溯）。"""
    script: List[Any] = [first_reply]
    if expect_calls == 2:
        script.append(RuntimeError("synthetic supplier error"))
    boundary = _Boundary(script)
    result = _run(monkeypatch, boundary, knowledge_base=dict(_FULL_BODY))
    assert len(boundary.base_calls) == expect_calls, boundary.calls
    assert result.supply_chain["data_sources"] == expected_sources
    assert result.supply_chain["upstream"] == _FULL_BODY["upstream"]
    # 评分回填未被类型错误中止（chokepoint type=null 不再触发 .lower() 崩溃）
    assert scoring_capture[0].get("chain_position") in ("upstream", "midstream")


def test_distinct_runs_do_not_share(monkeypatch, scoring_capture):
    """两次独立分析各自取数，仅一次共享不跨轮生效。"""
    boundary = _Boundary([_FULL_BODY, _FULL_BODY])
    first = _run(monkeypatch, boundary, knowledge_base={})
    second = _run(monkeypatch, boundary, knowledge_base={})
    assert len(boundary.base_calls) == 2
    assert first.supply_chain["company_position"] == _FULL_BODY["company_position"]
    assert second.supply_chain["company_position"] == _FULL_BODY["company_position"]


def test_placeholder_backfill_still_independent(monkeypatch, scoring_capture):
    """两次基础回复均不完整时，展示字段落到占位符，独立占位补查照常触发。"""
    # 基本面文本不含 上游/下游 关键词，让展示提取落到占位符
    result_obj = _result(
        fundamental_analysis="公司经营稳健，产能扩张，需求旺盛，政策支持，技术领先。" * 4
    )
    partial_reply = {"company_position": "产业链上游核心环节"}
    boundary = _Boundary([partial_reply, partial_reply])
    placeholder_kb = {"company_position": "产业链上游核心环节", "upstream": ["待分析"], "downstream": ["待分析"]}
    enriched = {
        "chain_position": "产业链上游核心环节",
        "upstream": ["补查上游"],
        "downstream": ["补查下游"],
    }
    result = _run(
        monkeypatch,
        boundary,
        result=result_obj,
        knowledge_base=placeholder_kb,
        enrich_return=enriched,
    )
    assert len(boundary.base_calls) == 2
    assert result.supply_chain["upstream"] == ["补查上游"]
    assert result.supply_chain["downstream"] == ["补查下游"]


_EMPTY_EVIDENCE_OVERRIDES: List[Tuple[str, Dict[str, Any], Dict[str, Any]]] = [
    ("upstream-null-item", {"upstream": ["null"]}, {"upstream": ["供应商A"]}),
    ("downstream-blank-item", {"downstream": ["  "]}, {"downstream": ["用户B"]}),
    ("industry-drivers-none-item", {"industry_drivers": ["None"]}, {"industry_drivers": ["制造升级"]}),
    (
        "chokepoints-empty-description",
        {"chokepoints": [{"type": "unknown", "description": ""}]},
        {"chokepoints": [{"type": "技术", "description": "制程瓶颈"}]},
    ),
    (
        "chokepoints-missing-type",
        {"chokepoints": [{"description": "制程瓶颈"}]},
        {"chokepoints": [{"type": "技术", "description": "制程瓶颈"}]},
    ),
    (
        "chokepoints-empty-type",
        {"chokepoints": [{"type": "", "description": "制程瓶颈"}]},
        {"chokepoints": [{"type": "技术", "description": "制程瓶颈"}]},
    ),
    (
        "company-position-placeholder-padding",
        {"company_position": " 待挖掘 "},
        {"company_position": "产业链上游核心环节"},
    ),
    (
        "us-china-null-sanction-risk",
        {"us_china_chain": {"role": "供应商", "sanction_risk": None, "dual_chain_impact": "显著"}},
        {"us_china_chain": {"sanction_risk": "低"}},
    ),
    (
        "us-china-empty-array-role",
        {"us_china_chain": {"role": [], "sanction_risk": "低", "dual_chain_impact": "可替代"}},
        {"us_china_chain": {"role": "供应商"}},
    ),
    # #139 类型错误反例：基本完整但坏字段（部分证据 ≠ 完整可复用），
    # 展示第二次真实取数恢复受影响字段
    (
        "mixed-bool-upstream",
        {"upstream": ["供应商A", True]},
        {"upstream": ["供应商A"]},
    ),
    (
        "mixed-false-item-upstream",
        {"upstream": ["供应商A", False]},
        {"upstream": ["供应商A"]},
    ),
    (
        "mixed-empty-container-downstream",
        {"downstream": ["用户B", {}]},
        {"downstream": ["用户B"]},
    ),
    (
        "object-role-partial-evidence",
        {"us_china_chain": {"role": {}, "sanction_risk": "低", "dual_chain_impact": "可替代"}},
        {"us_china_chain": {"role": "供应商"}},
    ),
    (
        "mixed-bool-chokepoint-item",
        {"chokepoints": [{"type": "技术", "description": "制程瓶颈"}, True]},
        {"chokepoints": [{"type": "技术", "description": "制程瓶颈"}]},
    ),
    (
        "all-illegal-chokepoint-items",
        {"chokepoints": [True]},
        {"chokepoints": [{"type": "技术", "description": "制程瓶颈"}]},
    ),
]


@pytest.mark.parametrize(
    "label,override,restored",
    _EMPTY_EVIDENCE_OVERRIDES,
    ids=[i[0] for i in _EMPTY_EVIDENCE_OVERRIDES],
)
def test_empty_evidence_display_refetches(monkeypatch, scoring_capture, label, override, restored):
    """字段非空但内容空心（["null"]/空白/空 description/None 风险）：不满足复用，展示再次取数恢复受影响字段。"""
    degraded = {**_FULL_BODY, **override}
    boundary = _Boundary([degraded, _FULL_BODY])
    # knowledge_base 置空，避免 KB 合并优先级掩盖被覆盖的字段
    result = _run(monkeypatch, boundary, knowledge_base={})
    assert len(boundary.base_calls) == 2, boundary.calls
    sc = result.supply_chain
    for key, expected in restored.items():
        if key == "chokepoints":
            # #139 blocker：type 与 description 都必须恢复，缺 type 的归一化
            # "unknown" 不得通过复用门泄漏到展示
            assert [(cp["type"], cp["description"]) for cp in sc["chokepoints"]] == [
                (cp["type"], cp["description"]) for cp in expected
            ]
        elif isinstance(expected, dict):
            assert all(sc[key].get(k) == v for k, v in expected.items())
        else:
            assert sc[key] == expected
    # #139：类型错误项不得被 str() 强转成 "True"/"{}" 假文本写入展示
    assert "True" not in str(sc)


@pytest.mark.parametrize(
    "label,override,expect_moat",
    [
        # 全非法卡点（仅哨兵）：不推断 moat，坏数据不进入评分输入
        pytest.param(
            "all-illegal-no-moat",
            {"chokepoints": [True]},
            None,
            id="all-illegal-no-moat",
        ),
        # 混合卡点：合法 dict 保留并按其真实内容推断（technology / weak）
        pytest.param(
            "mixed-keeps-valid-moat",
            {"chokepoints": [{"type": "技术", "description": "制程瓶颈"}, True]},
            ("technology", "weak"),
            id="mixed-keeps-valid-moat",
        ),
    ],
)
def test_strict_chokepoint_sentinel_scoring_inputs(
    monkeypatch, scoring_capture, label, override, expect_moat
):
    """#139 blocker：strict 坏卡点 None 哨兵不得被评分当成真实卡点推断。"""
    degraded = {**_FULL_BODY, **override}
    boundary = _Boundary([degraded, _FULL_BODY])
    _run(monkeypatch, boundary, knowledge_base={})
    assert len(boundary.base_calls) == 2, boundary.calls
    if expect_moat is None:
        assert "moat_type" not in scoring_capture[0]
        assert "moat_strength" not in scoring_capture[0]
    else:
        assert scoring_capture[0].get("moat_type") == expect_moat[0]
        assert scoring_capture[0].get("moat_strength") == expect_moat[1]


def test_report_timeout_skips_duplicate_and_next_run_recovers(monkeypatch, scoring_capture):
    boundary = _Boundary([TimeoutError(), _FULL_BODY])
    first = _run(monkeypatch, boundary, enrich_return={})
    assert len(boundary.base_calls) == 1
    assert first.research_framework and "llm" not in first.supply_chain["data_sources"]
    second = _run(monkeypatch, boundary)
    assert len(boundary.base_calls) == 2 and "llm" in second.supply_chain["data_sources"]


def test_optional_extractions_share_remaining_time(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(scs, "monotonic", lambda: now[0])
    monkeypatch.setattr(scs, "get_config", lambda: SimpleNamespace(llm_stream_response_timeout=600.0))
    config = {}
    with scs.report_extraction_budget():
        with scs.extraction_attempt("base", config):
            assert config["timeout"] == 30
        now[0] += 28
        with scs.extraction_attempt("enrichment", config):
            assert config["timeout"] == 2
        now[0] += 2
        with pytest.raises(TimeoutError), scs.extraction_attempt("base", config):
            pytest.fail("exhausted report budget allowed another call")
    outside = {}
    with scs.extraction_attempt("independent", outside):
        assert not outside


def test_extraction_leaves_process_proxy_unchanged(monkeypatch, scoring_capture):
    import os
    from src.services import research_scoring_service as rss

    proxy = "http://proxy.invalid"
    monkeypatch.setenv("HTTPS_PROXY", proxy)

    class CheckProxy(_Boundary):
        def __call__(self, *args, **kwargs):
            assert os.environ.get("HTTPS_PROXY") == proxy
            return super().__call__(*args, **kwargs)

    boundary = CheckProxy([_FULL_BODY])
    _run(monkeypatch, boundary)
    assert boundary.base_calls
    monkeypatch.setattr(rss, "get_config", scs.get_config)
    monkeypatch.setattr(rss, "native_completion_text", boundary)
    with scs.report_extraction_budget():
        with pytest.raises(TimeoutError), scs.extraction_attempt("base", {}):
            raise TimeoutError()
        assert ResearchScoringService().extract_supply_chain_from_llm(
            "600519", "贵州茅台", _result().fundamental_analysis
        ) == {}
    assert os.environ["HTTPS_PROXY"] == proxy
