# -*- coding: utf-8 -*-
"""研报体 v2 回归测试：经理终稿（manager_writeup）+ v2 模板渲染 + 渲染层修复。

全部离线（fake LLM / 无网络）。
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

import pytest

from src.deep_research_dims.manager_writeup import (
    DIM_SECTION_KEYS,
    PROTECTED_RESEARCH_SECTIONS,
    SECTION_FALLBACK_TITLES,
    _clean_title,
    _extract_json,
    generate_manager_writeup,
    section_title,
)
from src.deep_research_dims.render import (
    DIM_LABELS,
    VIEW_DIM_ORDER,
    _degraded_note,
    _dedup_history_rows,
    _format_cn,
    build_view,
    render_markdown,
    split_dim_sections,
    validate_structure,
)
from src.schemas.deep_research_dims import DIM_IDS, DIM_MODELS, HistoryDim, HistoryRow


def _dims() -> dict:
    return {d: DIM_MODELS[d]() for d in DIM_IDS}


@pytest.mark.parametrize("instruction", [
    "买入条件：股价回落至30元并放量站稳。止损条件：股价回落至35元并放量破位。",
    "买入条件：等待公司完成本轮信息披露、股价回落并站稳之后再按8.5执行。",
    "等股价回落至30以后再买，低于35就卖。",
])
def test_manager_execution_blocks_never_reenter_any_rendered_outlet(instruction: str) -> None:
    from src.schemas.report_schema import SniperPoints

    dims = _dims()
    dims["plan"] = dims["plan"].model_copy(update={"sniper_points": SniperPoints(
        ideal_buy=30.0, secondary_buy=28.0, stop_loss=24.0, take_profit=35.0,
    )})
    dims["technical"] = dims["technical"].model_copy(update={"narrative": "规则技术事实：现价31.92，量比1.5。"})
    block = instruction + "这些条件为本段结论，不得用其他方案替换。"
    prompts = []

    def wave(adapter, system, facts, **kwargs):
        prompts.append(system)
        return {
            "title_angle": block, "executive_summary": block,
            "section_titles": {"technical": block},
            "section_narratives": {"investment": block, "technical": block},
            "thesis_points": [{"header": "论点", "body": block}],
            "money_paths": [{"name": "路径", "playbook": block}],
            "risk_matrix": [{"risk": "风险", "impact": block, "trigger": block}],
            "scenario_triggers": {"optimistic": block}, "dim_verdicts": {"技术面": block},
        }

    with patch("src.deep_research_dims.manager_writeup._call_wave", side_effect=wave):
        manager = generate_manager_writeup(object(), "fixture", "300260", dims, [])
    view = build_view("fixture", "300260", "2026-10-24", [], dims, [], manager=manager)
    for template in ("deep_research_report_v2.j2", "deep_research_dual_track.j2"):
        rendered = render_markdown(view, template)
        assert instruction not in rendered
        assert "规则技术事实" in rendered
    assert not manager["title_angle"] and not manager["scenario_triggers"] and not manager["dim_verdicts"]
    # issue #66 A.2：technical 标题不再由经理输出（含指令文本）决定，规则标题强制
    assert manager["section_titles"]["technical"] == DIM_SECTION_KEYS["technical"]
    assert manager["section_narratives"]["technical"] == "规则技术事实：现价31.92，量比1.5。"
    # issue #116：操作表移至渲染层规则作战计划表，点位行来自规则 plan
    assert view["plan_rule_table"][2] == {"id": "T1-L", "scope": "空仓/未入场", "item": "首批入场", "detail": "30.0"}
    for prompt in prompts:
        assert "跌破31.3" not in prompt
        assert "触发条件+目标位" not in prompt
        assert "等什么价格" not in prompt


def test_degraded_evidence_cannot_reenter_global_manager_or_final_conclusion():
    dims = _dims()
    for key in ("fundamental", "capital", "scenarios", "conclusion", "signal"):
        dims[key] = dims[key].model_copy(update={"status": "degraded", "degraded_reason": "缺少可用输入"})
    invented = "主力净流入五亿元，目标价48.16，立即加仓"
    dims["business"] = dims["business"].model_copy(update={"narrative": "有独立来源的业务定性"})
    manager = {
        "title_angle": invented, "executive_summary": invented,
        "section_titles": {"investment": invented, "capital": invented},
        "section_narratives": {"investment": invented, "capital": invented, "business": "有独立来源的业务定性"},
        "thesis_points": [{"header": invented, "body": invented}],
        "risk_matrix": [{"risk": invented, "impact": invented, "trigger": invented}],
        "money_paths": [{"name": "资金驱动", "playbook": invented, "win_rate": "80%"}],
        "decision_matrix": [{"persona": "空仓者", "action": "加仓", "price_range": "48.16", "rationale": invented}],
        "scenario_triggers": {"optimistic": invented}, "dim_verdicts": {"资金面": invented},
    }
    view = build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=manager, final_conclusion=invented)
    markdown = render_markdown(view)
    assert "五亿元" not in markdown and "48.16" not in markdown and "立即加仓" not in markdown
    assert "有独立来源的业务定性" in markdown
    assert "未提供综合评级或操作建议" in markdown
    assert manager["section_narratives"]["investment"] == invented


def test_manager_generation_with_degraded_evidence_keeps_only_qualified_sections():
    dims = _dims()
    dims["capital"] = dims["capital"].model_copy(update={"status": "degraded", "degraded_reason": "单位未知"})
    llm = _WaveLLM()
    result = generate_manager_writeup(llm, "fixture", "300260", dims, [])
    assert not result["money_paths"] and not result["executive_summary"]
    assert "investment" not in result["section_narratives"]
    assert "capital" not in result["section_narratives"]
    assert "business" not in result["section_narratives"]


# ---------------------------------------------------------------------------
# _format_cn：JSON 裸奔治理
# ---------------------------------------------------------------------------


class TestFormatCn:
    def test_json_string_to_bullets(self):
        out = _format_cn('{"structure": "缺失", "count": 3}')
        assert "- **结构**：缺失" in out
        assert "- **count**：3" in out

    def test_token_map_key_translation(self):
        out = _format_cn({"unverified": 4, "not_applicable": 1})
        assert "- **未验证**：4" in out
        assert "- **不适用**：1" in out

    def test_nested_dict_and_none(self):
        out = _format_cn({"roe": {"value": None, "label": "偏低"}})
        assert "**roe**：" in out
        assert "**数值**：缺失" in out

    def test_list_of_scalars_and_dicts(self):
        out = _format_cn(["甲", {"name": "茅台酒", "tag": "核心"}])
        assert "- 甲" in out
        assert "- 名称：茅台酒；定位：核心" in out

    def test_plain_string_passthrough(self):
        assert _format_cn("普通文本") == "普通文本"


# ---------------------------------------------------------------------------
# 降级原因收敛（Pydantic 报错不进投资人可见文本）
# ---------------------------------------------------------------------------


class TestDegradedNoteSanitize:
    def test_validation_error_collapsed(self):
        reason = "7 validation errors for OwnershipDim\ntop_holders.0\n  Input should be a valid string"
        note = _degraded_note(type("D", (), {"status": "degraded", "degraded_reason": reason})())
        assert "数据校验未通过" in note
        assert "Input should be" not in note
        assert "validation error" not in note

    def test_reason_truncated_to_first_line(self):
        reason = "接口超时：连接 search backend 失败\nTraceback...more"
        note = _degraded_note(type("D", (), {"status": "degraded", "degraded_reason": reason})())
        assert "Traceback" not in note
        assert "接口超时" in note

    def test_ok_status_empty_note(self):
        assert _degraded_note(type("D", (), {"status": "ok", "degraded_reason": None})()) == ""


# ---------------------------------------------------------------------------
# manager_writeup：JSON 提取 / 清洗 / 三波生成与降级
# ---------------------------------------------------------------------------


class TestExtractJson:
    def test_one_extra_closing_brace(self) -> None:
        """Keep literal braces inside JSON strings and require a complete outer object."""
        obj = {"section_narratives": {"business": '引用 "}" 后还有正文 {样本}'}}
        text = json.dumps(obj, ensure_ascii=False)
        assert _extract_json(text + "}") == obj
        for invalid in (text[:-1], text + "}}", text + "{}", text + " extra }", text + "} extra"):
            assert _extract_json(invalid) == {}

    def test_think_block_stripped(self):
        out = _extract_json("<think>推理</think>\n{\"a\": 1}")
        assert out == {"a": 1}

    def test_garbage_around_json(self):
        out = _extract_json("前置说明\n{\"a\": 1}\n后续备注")
        assert out == {"a": 1}

    def test_invalid_returns_empty(self):
        assert _extract_json("没有JSON") == {}


class TestCleanTitle:
    def test_markdown_symbols_removed(self):
        assert _clean_title("**不是 X，而是 Y**") == "不是 X，而是 Y"

    def test_length_capped(self):
        assert len(_clean_title("长" * 100)) == 45


class _WaveLLM:
    """按 system 内容区分波次返回 JSON 的 fake LLM。"""

    def __init__(self, fail_waves: set | None = None, raise_all: bool = False):
        self.fail_waves = fail_waves or set()
        self.raise_all = raise_all
        self.calls = 0

    def call_text(self, messages, **kwargs):
        if self.raise_all:
            raise RuntimeError("llm down")
        self.calls += 1
        system = messages[0]["content"]
        if '"title_angle"' in system:
            wave = "A"
            payload = {
                "title_angle": "高端白酒现金流平台**",
                "executive_summary": "定性与公式与条件与跟踪清单。" * 10,
                "section_titles": {k: f"判断句标题{k}" for k in list(SECTION_FALLBACK_TITLES) + list(DIM_SECTION_KEYS)},
                "dim_verdicts": {k: f"{k}定性" for k in ("基本面", "消息面", "资金面", "情绪面", "技术面", "宏观")},
            }
        elif '"worldview"' in system:
            wave = "B"
            payload = {
                "section_narratives": {k: f"四段式论述{'内容' * 30}" for k in SECTION_FALLBACK_TITLES},
                "thesis_points": [
                    {"header": f"判断句论点{i}", "body": f"第一句含数字{i}。" + "展开论述。" * 12}
                    for i in range(3)
                ],
                "risk_matrix": [
                    {"risk": f"风险{i}", "impact": f"影响路径{i}", "trigger": f"毛利率破{28 + i}%"}
                    for i in range(3)
                ],
                "money_paths": [
                    {"name": f"路径{i}", "win_rate": f"约{50 - i * 10}%", "playbook": f"触发条件{i}，目标位看到{i}。" + "执行要点。" * 6}
                    for i in range(3)
                ],
                "decision_matrix": [
                    {
                        "persona": f"状态{i}",
                        "action": f"指令{i}",
                        "price_range": "",
                        "rationale": f"理由{i}含数字",
                    }
                    for i in range(3)
                ],
                "scenario_triggers": {
                    "optimistic": "收入增速超30%",
                    "neutral": "收入增速15-30%",
                    "pessimistic": "毛利率破28%",
                },
            }
        else:
            wave = "C"
            payload = {"section_narratives": {k: f"维度论述{'内容' * 30}" for k in DIM_SECTION_KEYS}}
        if wave in self.fail_waves:
            return type("R", (), {"content": "not json at all"})()
        return type("R", (), {"content": json.dumps(payload, ensure_ascii=False)})()


class TestGenerateManagerWriteup:
    def test_three_waves_success(self):
        llm = _WaveLLM()
        out = generate_manager_writeup(llm, "贵州茅台", "600519", _dims(), [])
        assert llm.calls == 3
        assert out["title_angle"] == "高端白酒现金流平台"  # ** 被清洗
        assert len(out["executive_summary"]) >= 30
        assert set(out["section_titles"]) == set(SECTION_FALLBACK_TITLES) | set(DIM_SECTION_KEYS)
        assert set(out["section_narratives"]) == set(SECTION_FALLBACK_TITLES) | set(DIM_SECTION_KEYS)
        # 波 B 新增两块：首屏论点 + 风险矩阵
        assert len(out["thesis_points"]) == 3
        assert all(t["header"] and len(t["body"]) >= 30 for t in out["thesis_points"])
        assert len(out["risk_matrix"]) == 3
        assert all(r["risk"] and r["impact"] for r in out["risk_matrix"])
        # 波 B 扩展：赚钱路径/情景触发（issue #116：操作表移至渲染层，经理产物无 decision_matrix）
        assert len(out["money_paths"]) == 3
        assert all(p["name"] and p["playbook"] for p in out["money_paths"])
        assert "decision_matrix" not in out
        assert set(out["scenario_triggers"]) == {"optimistic", "neutral", "pessimistic"}
        # 波 A 扩展：六维小计定性
        assert out["dim_verdicts"]["基本面"] == "基本面定性"

    def test_wave_b_missing_fields_degrade_to_empty(self):
        """波 B JSON 合法但缺 thesis_points/risk_matrix 键 → 两块降级为空，叙事不受影响。"""

        class _PartialLLM:
            calls = 0

            def call_text(self, messages, **kwargs):
                self.calls += 1
                system = messages[0]["content"]
                if '"title_angle"' in system:
                    payload = {"title_angle": "t", "section_titles": {}}
                elif '"worldview"' in system:
                    payload = {"section_narratives": {"investment": "论述" * 30}}
                else:
                    payload = {"section_narratives": {}}
                return type("R", (), {"content": json.dumps(payload, ensure_ascii=False)})()

        llm = _PartialLLM()
        out = generate_manager_writeup(llm, "贵州茅台", "600519", _dims(), [])
        assert out["section_narratives"].get("investment")
        assert out["thesis_points"] == []
        assert out["risk_matrix"] == []

    def test_wave_failure_degrades_only_that_wave(self):
        llm = _WaveLLM(fail_waves={"C"})
        out = generate_manager_writeup(llm, "贵州茅台", "600519", _dims(), [])
        assert out["title_angle"]
        # 受保护的 capital/technical 由资格链强制注入（dim 默认 ok，叙述为空）
        assert set(out["section_narratives"]) == set(SECTION_FALLBACK_TITLES) | set(PROTECTED_RESEARCH_SECTIONS)

    def test_llm_down_returns_empty(self):
        out = generate_manager_writeup(_WaveLLM(raise_all=True), "贵州茅台", "600519", _dims(), [])
        # issue #116：操作表移至渲染层规则作战计划表，经理产物不再携带 decision_matrix
        assert "decision_matrix" not in out
        # issue #66 A.2：capital/technical 标题由规则给出、正文复用研究员叙述（此处为空）
        assert out == {
            "title_angle": "",
            "executive_summary": "",
            "section_titles": {
                "market": "盘面解读", "valuation": "估值依据",
                "technical": DIM_SECTION_KEYS["technical"], "capital": DIM_SECTION_KEYS["capital"],
            },
            "section_narratives": {"market": "", "valuation": "", "technical": "", "capital": ""},
            "thesis_points": [],
            "risk_matrix": [],
            "money_paths": [],
            "scenario_triggers": {},
            "dim_verdicts": {},
        }

    def test_none_adapter_returns_empty(self):
        assert generate_manager_writeup(None, "贵州茅台", "600519", _dims(), [])["section_titles"] == {}


class TestSectionTitleFallback:
    def test_no_manager_uses_fallback(self):
        assert section_title(None, "business") == DIM_SECTION_KEYS["business"]
        assert section_title({}, "investment") == SECTION_FALLBACK_TITLES["investment"]

    def test_manager_title_wins(self):
        mgr = {"section_titles": {"business": "不是壳，而是平台"}}
        assert section_title(mgr, "business") == "不是壳，而是平台"
        assert section_title(mgr, "capital") == DIM_SECTION_KEYS["capital"]


# ---------------------------------------------------------------------------
# v2 模板渲染：全量 + 降级路径
# ---------------------------------------------------------------------------


_MANAGER = {
    "title_angle": "高端白酒现金流平台，缺乏催化的观察窗口",
    "executive_summary": "不是简单的板块β标的，而是品牌现金流平台。成立条件：批价企稳、动销改善、外资回流。真正要跟踪的不是目标价，而是批价与动销数据。",
    "section_titles": {
        "investment": "不是板块β，而是独立现金流",
        "business": "品牌护城河完好，但数据盲区扩大",
    },
    "section_narratives": {
        "investment": "判断：观察。机制：缺乏催化。数据：总分 53 分。脆弱点：批价继续下行。",
        "business": "判断：护城河完好。机制：产地与工艺不可复制。数据：毛利率领先同业。脆弱点：批价倒挂。",
    },
}


class TestRenderV2:
    def _view(self, manager=None):
        dims = _dims()
        return build_view(
            "贵州茅台", "600519", "2026-10-03T08:29:00", ["筹码分布数据缺失"], dims, [],
            report_id="600519_20261003test", manager=manager,
        )

    def test_structure_complete_with_manager(self):
        md = render_markdown(self._view(_MANAGER))
        assert validate_structure(md) == []
        assert md.startswith("# 贵州茅台（600519）深度投研：高端白酒现金流平台")
        # 经理概括保留在结论段，首屏展示规则判断与已有事实。
        front = md.split("## 一、结论")[0]
        conclusion = md.split("## 一、结论")[1].split("## 二、盘面")[0]
        assert "## 内容概括" not in md and "不是简单的板块β标的" not in front
        assert conclusion.count("不是简单的板块β标的") == 1
        # P0-1 后节标题只在 ## 行渲染一次，节首不再重复粗体行
        assert "## 一、结论：不是板块β，而是独立现金流" in md
        assert md.count("**不是板块β，而是独立现金流**") == 0
        assert "### 业务画像与竞争地位｜品牌护城河完好，但数据盲区扩大" in md
        assert "维度论述" not in md  # 无此 key 不渲染
        assert md.count("**报告结论**") == 0  # v1 重复块不复发

    def test_structure_complete_without_manager(self):
        md = render_markdown(self._view(None))
        assert validate_structure(md) == []
        assert "### 业务画像与竞争地位" in md
        assert "## 内容概括" not in md

    def test_protected_section_heading_not_duplicated_when_opinion_equals_label(self):
        """issue #66 followup：受保护节规则标题与节名相同时渲染单标题，
        与节名不同的经理标题仍保留。"""
        md = render_markdown(self._view(_MANAGER))
        assert md.count("### 资金面分析") == 1
        assert md.count("### 技术面分析") == 1
        assert "资金面分析｜资金面分析" not in md
        assert "技术面分析｜技术面分析" not in md
        # 与节名不同的经理标题照常并列，抑制不扩大化
        assert "### 业务画像与竞争地位｜品牌护城河完好，但数据盲区扩大" in md

    def test_degraded_dim_sanitized_in_report(self):
        dims = _dims()
        reason = "7 validation errors for SentimentDim\nunverified_count\n  Input should be a valid integer"
        dims["sentiment"] = dims["sentiment"].model_copy(
            update={"status": "degraded", "degraded_reason": reason}
        )
        view = build_view("贵州茅台", "600519", "2026-10-03T08:29:00", [], dims, [])
        md = render_markdown(view)
        assert "数据校验未通过" in md
        assert "Input should be" not in md

    def test_business_json_field_formatted(self):
        dims = _dims()
        dims["business"] = dims["business"].model_copy(
            update={
                "main_products": {
                    "structure": "数据缺失",
                    "products_known": [{"name": "茅台酒", "tag": "核心大单品"}],
                }
            }
        )
        view = build_view("贵州茅台", "600519", "2026-10-03T08:29:00", [], dims, [])
        md = render_markdown(view)
        assert "- **结构**：数据缺失" in md
        assert "- 名称：茅台酒；定位：核心大单品" in md
        assert '{"' not in md  # 无裸 JSON 语法（键名保留原文可接受）

    def test_scenario_names_translated(self):
        dims = _dims()
        from src.schemas.value_scenarios import Scenario, ValueScenarios

        dims["scenarios"] = dims["scenarios"].model_copy(
            update={
                "scenarios": ValueScenarios(
                    scenarios=[
                        Scenario(type="optimistic", probability=0.5, value_anchor=10.0),
                        Scenario(type="pessimistic", probability=0.5, value_anchor=8.0),
                    ]
                ),
                "probability_sum": 1.0,
            }
        )
        view = build_view("贵州茅台", "600519", "2026-10-03T08:29:00", [], dims, [])
        md = render_markdown(view)
        assert "| 乐观 |" in md
        assert "| 悲观 |" in md
        assert "optimistic" not in md

    def test_split_sections_by_marker(self):
        md = render_markdown(self._view(_MANAGER))
        sections = split_dim_sections(md)
        assert set(sections) == set(VIEW_DIM_ORDER)
        for dim_id in VIEW_DIM_ORDER:
            assert sections[dim_id].startswith(f"### {DIM_LABELS[dim_id]}"), dim_id

    def test_history_dedup(self):
        rows = [
            HistoryRow(report_id="r1", created_at="2026-10-02T10:00", rating_hint="中性", one_sentence="X"),
            HistoryRow(report_id="r2", created_at="2026-10-02T11:00", rating_hint="中性", one_sentence="X"),
            HistoryRow(report_id="r3", created_at="2026-10-01T10:00", rating_hint="中性", one_sentence="Y"),
        ]
        history = HistoryDim(rows=rows)
        kept = _dedup_history_rows(history)
        assert len(kept) == 2
        view = build_view(
            "贵州茅台", "600519", "2026-10-03T08:29:00", [], _dims(), [],
            manager=_MANAGER,
        )
        assert isinstance(view["report_type"], str)


# ---------------------------------------------------------------------------
# 回归：机器契约行不被术语中文化 / 结构化字段截断不产生无效 JSON
# ---------------------------------------------------------------------------


class TestMachineLinesUntouched:
    def test_anchor_and_marker_lines_keep_dim_id(self):
        dims = _dims()
        view = build_view(
            "贵州茅台", "600519", "2026-10-03T08:29:00", [], dims, [],
            report_id="r1", manager=_MANAGER,
        )
        md = render_markdown(view)
        assert "<!-- dim:business -->" in md  # 子报告切分标记保留（split_dim_sections 依赖）
        assert '<a name=' not in md  # 裸锚点已删：前端 react-markdown 丢弃原始 HTML，锚点既无效又是文本噪音
        assert "sec-dim-业务" not in md


class TestCoerceCapKeepsValidJson:
    def test_long_structured_dict_stays_valid_json(self):
        from src.agent.deep_research.orchestrator import _coerce_researcher_value

        big = {
            "structure": "说明" * 100,
            "products_known": [{"name": "茅台酒", "tag": "核心" * 80}],
        }
        out = _coerce_researcher_value("main_products", big)
        parsed = json.loads(out)  # 截断上限内必须是合法 JSON（cn 过滤器可解析）
        assert parsed["products_known"][0]["name"] == "茅台酒"

    def test_summary_subkey_extracted(self):
        from src.agent.deep_research.orchestrator import _coerce_researcher_value

        assert _coerce_researcher_value("note", {"summary": "要点"}) == "要点"


# ---------------------------------------------------------------------------
# 投资人可读性：财务指标块 / 贝叶斯摘要 / 键名中文化 / 标题去冒号
# ---------------------------------------------------------------------------


class TestInvestorReadableFormatting:
    def test_metric_block(self):
        from src.deep_research_dims.render import _format_metric_block

        md = _format_metric_block(
            {
                "roe": {"value": 7.9, "score": 45.0, "label": "偏弱"},
                "gross_margin": {"value": 30.93, "score": 65.0, "label": "中高"},
                "revenue_yoy": {"value": None, "score": None, "label": "数据缺失"},
                "scissors": -3.5,
            }
        )
        assert "- ROE（净资产收益率）：7.9%（评价：偏弱）" in md
        assert "- 毛利率：30.93%（评价：中高）" in md
        assert "营收同比增速：" not in md
        assert "增速差（归母净利润同比减营收同比）：-3.5 个百分点" in md
        assert "score" not in md  # 内部评分不进投资人文本

    def test_bayes_summary_percent(self):
        from src.deep_research_dims.render import _bayes_summary

        bayes = type(
            "B",
            (),
            {"bayesian": type("M", (), {"prior_p": 0.2695, "posterior_p": 0.2695, "edge": -0.230533, "position_suggestion": "0-1%"})()},
        )()
        line = _bayes_summary(bayes)
        assert "先验胜率 27.0% → 后验胜率 27.0%" in line
        assert "Edge -0.23" in line

    def test_cn_key_translation(self):
        out = _format_cn({"source_grade": "推断", "index_environment_for_context_only": {"sh000001": {"change_pct": 0.3}}})
        assert "- **来源等级**：推断" in out
        assert "当日大盘环境（仅背景参考）" in out
        assert "涨跌幅" in out

    def test_title_colon_becomes_comma(self):
        assert _clean_title("中性观察：期望上行仅1.25%") == "中性观察，期望上行仅1.25%"

    def test_business_parse_strips_noise_key(self):
        from src.deep_research.researchers.business import parse

        dim, _ = parse(
            {
                "main_products": {"products": ["晶闸管"], "index_environment_for_context_only": {"a": 1}},
                "competitive_position": {"position": "中型IDM", "index_environment_for_context_only": {"b": 2}},
            },
            1,
        )
        assert "index_environment_for_context_only" not in dim.main_products
        assert "index_environment_for_context_only" not in dim.competitive_position
        assert dim.main_products["products"] == ["晶闸管"]

    def test_report_has_readability_aids(self):
        from src.schemas.report_schema import SniperPoints

        dims = _dims()
        # 有效方案（issue #116 审查反例 3：买卖脚注仅在有有效点位时展示）
        dims["plan"] = dims["plan"].model_copy(
            update={"sniper_points": SniperPoints(ideal_buy=23.0, secondary_buy=21.0, stop_loss=19.5, take_profit=36.19)}
        )
        view = build_view(
            "贵州茅台", "600519", "2026-10-03T08:29:00", [], dims, [],
            report_id="r1", manager=_MANAGER,
        )
        md = render_markdown(view)
        assert "📌 怎么读这张表" in md
        assert "术语速查" in md


# ---------------------------------------------------------------------------
# 卖方首屏展示层：隐含空间 / 期望值敏感性 / 财务快照 / 论点 / 风险矩阵
# ---------------------------------------------------------------------------


class TestSellSideView:
    def _dims_full(self) -> dict:
        """注入完整情景 + 现价 + 财务指标的典型视图数据。"""
        from src.schemas.report_schema import DataPerspective, PricePosition
        from src.schemas.value_scenarios import Scenario, ValueScenarios

        from src.schemas.report_schema import SniperPoints

        dims = _dims()
        dims["data"] = dims["data"].model_copy(
            update={"perspective": DataPerspective(price_position=PricePosition(current_price=31.92))}
        )
        dims["plan"] = dims["plan"].model_copy(
            update={"sniper_points": SniperPoints(ideal_buy=27.5, secondary_buy=26.5, stop_loss=24.0, take_profit=33.0)}
        )
        dims["scenarios"] = dims["scenarios"].model_copy(
            update={
                "scenarios": ValueScenarios(
                    scenarios=[
                        Scenario(type="optimistic", probability=0.25, value_anchor=41.5),
                        Scenario(type="neutral", probability=0.5, value_anchor=31.92),
                        Scenario(type="pessimistic", probability=0.25, value_anchor=23.94),
                    ]
                ),
                "probability_sum": 1.0,
                "expected_value": 32.32,
                "current_pe_ttm": 51.0,
                "time_paths": {
                    "1天/1周": "缩量企稳则延续 22-22.5 震荡；放量突破 22.8 上看 23.5",
                    "1月": "月线放量突破 24 则上看 26；跌破 20 下看 18.5",
                },
            }
        )
        dims["fundamental"] = dims["fundamental"].model_copy(
            update={
                "profitability": {
                    "roe": {"value": 7.9, "label": "偏弱"},
                    "gross_margin": {"value": 30.93, "label": "中高"},
                },
                "valuation_detail": {"pe_ttm": 51.0, "pb": 4.2, "market_cap": "235亿"},
            }
        )
        from src.schemas.research_framework import (
            DimensionScore,
            IndicatorScore,
            ResearchFramework,
        )

        dims["six_dim"] = dims["six_dim"].model_copy(
            update={
                "framework": ResearchFramework(
                    dimension_total=45.95,
                    dimensions=[
                        DimensionScore(
                            dimension="基本面",
                            weight=0.3,
                            score=46.58,
                            indicators=[
                                IndicatorScore(
                                    name="业务与财务健康", score=46.67, weight=0.5,
                                    summary="财务健康分 46.67/100（可得 3 项指标均值）",
                                )
                            ],
                        )
                    ],
                )
            }
        )
        return dims

    def test_upside_pct(self):
        from src.deep_research_dims.render import _upside_pct

        assert _upside_pct(32.32, 31.92) == 1.3
        assert _upside_pct(28.0, 31.92) == -12.3
        assert _upside_pct(None, 31.92) is None
        assert _upside_pct(32.32, "N/A") is None
        assert _upside_pct(32.32, 0) is None
        assert _upside_pct("abc", 31.92) is None

    def test_ev_sensitivity_matrix(self):
        from src.deep_research_dims.render import _ev_sensitivity

        md = _ev_sensitivity(_dims()["scenarios"].__class__())  # 空情景 → 空串
        assert md == ""
        # 空 ScenariosDim（属性在但 scenarios.scenarios 为 None）
        from src.deep_research_dims.render import _ev_sensitivity as f

        dims = self._dims_full()
        out = f(dims["scenarios"])
        assert "中性概率 40%" in out and "中性概率 60%" in out
        assert "| 中性锚不变 | 32.40 | 32.32 | 32.24 |" in out
        assert "| 中性锚 -10% | 31.12 | 30.72 | 30.32 |" in out
        assert "| 中性锚 +10% | 33.68 | 33.92 | 34.16 |" in out

    def test_fin_snapshot_with_gaps(self):
        """issue #117：首屏快照收敛后，估值快照承载核验表未承载的 PE/PB/
        市值（单位/评价），四项盈利/成长指标由盈利质量块承载，不重复渲染；
        不宣称「最新披露期」报告期。"""
        from src.deep_research_dims.render import _valuation_snapshot

        dims = self._dims_full()
        md = _valuation_snapshot(dims["fundamental"])
        assert "| ROE |" not in md  # 盈利质量块承载，不重复
        assert "PE(TTM)：51.00 倍" in md  # 倍数指标不加 %
        assert "PB：4.20 倍" in md
        assert "市值：235亿" in md  # 旧载荷字符串市值原样保留
        assert "最新披露期" not in md
        assert "估值评价：" not in md and "数据缺失" not in md  # fixture 无缺口、无 assessment

    def test_first_page_renders_thesis_risks_upside(self):
        manager = {
            **_MANAGER,
            "thesis_points": [
                {"header": "MOSFET已是增长引擎", "body": "2026H1收入11.71亿、占比56%，毛利率31.4%。" + "这是定价错位。"}
            ] * 3,
            "risk_matrix": [
                {"risk": "成熟制程价格战再起", "impact": "2025年毛利率已降5.4pct", "trigger": "毛利率破28%"}
            ] * 2,
        }
        view = build_view(
            "捷捷微电", "300623", "2026-10-03T18:00:00", [], self._dims_full(), [],
            report_id="r2", manager=manager,
        )
        md = render_markdown(view)
        assert validate_structure(md) == []
        # issue #114 复审：论点移到结论节，首屏唯一判断出口
        front = md.split("## 一、结论")[0]
        conclusion = md.split("## 一、结论")[1].split("## 二、盘面")[0]
        assert "■ **MOSFET已是增长引擎。**" not in front
        # 同条目复述经 exact 去重只保留一次（issue #114 复审三）
        assert conclusion.count("■ **MOSFET已是增长引擎。**") == 1 and "核心论点" in conclusion
        # 评级行隐含空间保留；首屏 PE/PB 条已删（issue #117：同源倍数收敛到基本面）
        assert "参考价差：**1.3%**" in md
        assert "PE(TTM)：51.0 倍" not in md and "PB：4.2 倍" not in md
        # issue #117：首屏财务快照整节归入基本面，不再出现在首屏
        assert "## 财务快照" not in md
        fundamental = split_dim_sections(md)["fundamental"]
        assert "估值快照" in fundamental and "PE(TTM)：51.00 倍" in fundamental and "PB：4.20 倍" in fundamental
        # 风险矩阵节与表
        assert "## 四、风险矩阵" in md
        assert "| 成熟制程价格战再起 | 2025年毛利率已降5.4pct | 毛利率破28% |" in md
        # 估值敏感性出现在走势节
        assert "期望值敏感性" in md
        assert "| 中性锚不变 | 32.40 | 32.32 | 32.24 |" in md
        # 子报告切分不受影响
        sections = split_dim_sections(md)
        assert set(sections) == set(VIEW_DIM_ORDER)

    def test_first_page_degrades_without_new_fields(self):
        """manager 无 thesis_points/risk_matrix → 论点区不渲染，风险节回退占位，结构仍完整。"""
        view = build_view(
            "捷捷微电", "300623", "2026-10-03T18:00:00", [], self._dims_full(), [],
            report_id="r3", manager=_MANAGER,
        )
        md = render_markdown(view)
        assert validate_structure(md) == []
        assert "核心论点" not in md
        assert "## 四、风险矩阵" in md
        assert "（情报维度未产出风险条目，本节为占位）" in md
        assert "参考价差：**1.3%**" in md  # 规则计算不依赖 LLM

    def test_clean_header_punctuation_boundary(self):
        """P0-2：论点标题在句读边界截断，不硬切成残句。"""
        from src.deep_research_dims.manager_writeup import _clean_header

        # 长句在 limit 内最后一个句读处切开，无尾部标点
        assert _clean_header("偏离MA250达-21%，中长期处于显著弱势区间") == "偏离MA250达-21%"
        # ≤limit 的标题保留原句、只收尾部标点（尊重 LLM 完整判断，不过度截断）
        assert _clean_header("赔率不足，不值得追。") == "赔率不足，不值得追"
        assert _clean_header("市场隐含0.45高于后验0.28，定价偏贵") == "市场隐含0.45高于后验0.28"

    def test_clean_event_date(self):
        """P0-4：未闭合括号/超长日期收口。"""
        from src.deep_research_dims.render import _clean_event_date

        assert _clean_event_date("未知(按A股规则需在2026年4月30日") == "未知"
        assert _clean_event_date("2026-10-23") == "2026-10-23"
        assert _clean_event_date("") == "日期待定"
        assert _clean_event_date(None) == "日期待定"
        assert _clean_event_date("2026年三季报（预计10月下旬披露）") == "2026年三季报（预计10月下旬披露）"
        assert _clean_event_date("超长日期描述" * 10).endswith("…")

    def test_score_band_view(self):
        """评分区间条 + 结算日期（生成后 1 个月）。"""
        from src.deep_research_dims.render import _score_band_view

        v = _score_band_view(45.95, "2026-10-04T08:42:06")
        assert v["score"] == "45.95" and v["band"] == "中性震荡"
        assert v["settlement"] == "2026-11-04"
        assert _score_band_view(40, "2026-10-04")["band"] == "观望偏空"
        assert _score_band_view(80, "2026-10-04")["band"] == "强烈看多"
        assert _score_band_view(None, "2026-10-04")["band"] == "数据不足"
        # 跨年
        assert _score_band_view(50, "2026-12-15")["settlement"] == "2027-01-15"

    def test_first_page_renders_v4_blocks(self):
        """P1：赚钱路径/决策矩阵/评分区间条/情景触发条件/小计定性全渲染。"""
        manager = {
            **_MANAGER,
            "thesis_points": [{"header": "MOSFET已是增长引擎", "body": "2026H1收入11.71亿、占比56%。" + "这是定价错位。"}] * 3,
            "money_paths": [
                {"name": "财报验证驱动", "win_rate": "约50%", "playbook": "三季报毛利率≥33%右侧介入，持有至年报。" + "看订单变现重估。"}
            ] * 2,
            "scenario_triggers": {"optimistic": "单季收入≥6亿", "neutral": "收入4-6亿", "pessimistic": "毛利率破28%"},
            "dim_verdicts": {"基本面": "最大拖累项，改善需证据"},
        }
        view = build_view(
            "至纯科技", "603690", "2026-10-04T08:42:06", [], self._dims_full(), [],
            report_id="r4", manager=manager,
        )
        md = render_markdown(view)
        assert validate_structure(md) == []
        # issue #114：总分与区间只保留在第五节评分表一处
        assert "## 评分区间" not in md
        assert md.count("加权总分") == 1 and md.count("结算验证") == 1
        assert "**加权总分：45.95/100 —— 中性震荡**" in md
        assert "2026-11-04 结算验证" in md
        # issue #115 审查收敛：旧「三条赚钱路径」节移除；老形态 playbook 经
        # 交易指令守卫刨掉动作条款（「右侧介入/持有至年报」不是事件核验），
        # 独立研究原义条款保留为待定事项（issue #115 复审）
        assert "## 三条赚钱路径" not in md
        assert "三季报毛利率≥33%右侧介入" not in md
        assert "持有至年报" not in md
        assert md.count(
            "| 待定 | 财报验证驱动（路径跟踪事项） | — | 看订单变现重估。 |"
        ) == 1
        # issue #116：一张规则作战计划表承载点位与适用状态，旧两表形态消失
        assert "**按持仓状态的操作决策**" not in md
        assert "独立技术点位与模拟记录" not in md
        assert "**规则作战计划**" in md
        assert "| T1-L | 空仓/未入场 | 首批入场 | 27.5 |" in md
        # issue #116 复审：补仓以首批成交为前提，适用状态不再是空仓语义
        assert "| T1-R | 首批成交后 | 补仓 | 26.5 |" in md
        assert "| T1-SL | 已持仓（参考） | 止损 | 24.0 |" in md
        assert "| T1-S1 | 已持仓（参考） | 止盈 | 33.0 |" in md
        assert "27.5 / 26.5" not in md and "24 / 33" not in md
        # 情景触发条件列
        assert "| 单季收入≥6亿 |" in md and "| 收入4-6亿 |" in md and "| 毛利率破28% |" in md
        # 时间轴表格
        assert "| 时间轴 | 触发条件与目标位 |" in md
        # 维度小计定性
        assert "**小计：最大拖累项，改善需证据**" in md

    def test_event_plans_date_cleaned_in_report(self):
        """P0-4 集成：脏日期经 event_plans 视图清洗后进事件表格。"""
        from src.schemas.deep_research_dims import EventPlan

        dims = self._dims_full()
        dims["intel"] = dims["intel"].model_copy(
            update={
                "event_calendar": [
                    EventPlan(event="2026年三季报", date="未知(按A股规则需在2026年4月30日", outcomes=["超预期"], plans=["执行 T1-R"])
                ]
            }
        )
        view = build_view("至纯科技", "603690", "2026-10-04T08:42:06", [], dims, [], report_id="r5", manager=_MANAGER)
        md = render_markdown(view)
        assert "| 未知 | 2026年三季报 |" in md
        assert "未知(按A股规则需在2026年4月30日" not in md

    def test_truncation_notes_rendered_in_intel_section(self):
        """条数上限丢弃披露随报告保存并渲染（issue #40：不静默丢失）。"""
        from src.schemas.deep_research_dims import EventPlan

        dims = self._dims_full()
        dims["intel"] = dims["intel"].model_copy(
            update={
                "event_calendar": [EventPlan(event="三季报", date="2026-10-30", outcomes=["超预期"], plans=["回调加仓"])],
                "truncation_notes": ["未来事件超出 10 项上限，丢弃 1 项"],
            }
        )
        view = build_view("至纯科技", "603690", "2026-10-04T08:42:06", [], dims, [], report_id="r5", manager=_MANAGER)
        md = render_markdown(view)
        assert "内容限制披露" in md
        assert "未来事件超出 10 项上限，丢弃 1 项" in md

    def test_truncation_notes_rendered_in_both_report_templates(self):
        """审查 P2：两种深研模板（v2 与 v1 回溯）都渲染披露，兼容路径不缺。"""
        from src.schemas.deep_research_dims import EventPlan

        dims = self._dims_full()
        dims["intel"] = dims["intel"].model_copy(
            update={
                "event_calendar": [EventPlan(event="三季报", date="2026-10-30")],
                "truncation_notes": ["未来事件超出 10 项上限，丢弃 1 项"],
            }
        )
        view = build_view("至纯科技", "603690", "2026-10-04T08:42:06", [], dims, [], report_id="r5", manager=_MANAGER)
        for template in ("deep_research_report_v2.j2", "deep_research_dual_track.j2"):
            md = render_markdown(view, template_name=template)
            assert "未来事件超出 10 项上限，丢弃 1 项" in md, template


def test_manager_cannot_rewrite_degraded_or_skipped_dimension_as_valid_conclusion():
    dims = _dims()
    dims["capital"] = DIM_MODELS["capital"](status="degraded", degraded_reason="choice:netinflow_unit_unconfirmed", narrative="资金单位未确认，金额结论不可用")
    dims["technical"] = DIM_MODELS["technical"](status="skipped")
    dims["business"] = dims["business"].model_copy(update={"narrative": "已验证业务事实"})
    manager = {"section_titles": {"capital": "机构用脚投票"}, "section_narratives": {"capital": "主力净买入1亿元，建议加仓", "technical": "趋势确认", "business": "已验证业务事实"}}
    view = build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=manager)
    assert view["section_narrative"]("capital") == ""
    assert view["section_narrative"]("technical") == ""
    assert view["section_title"]("capital") != "机构用脚投票"
    assert view["section_narrative"]("business") == ""
    rendered = render_markdown(view)
    assert "已验证业务事实" in rendered
    assert "主力净买入1亿元" not in rendered and "资金单位未确认" in rendered


def test_plan_table_is_rule_generated_not_manager_rewritten():
    """终局语义（issue #116 迁移）：规则作战计划表由规则 plan 装配，
    经理矩阵（含矛盾点位/自拟价）不进入经理产物，更不进渲染。"""
    from src.schemas.report_schema import SniperPoints

    dims = _dims()
    dims["plan"] = dims["plan"].model_copy(
        update={"sniper_points": SniperPoints(ideal_buy=133.16, secondary_buy=128.66, stop_loss=119.66, take_profit=189.15)}
    )
    manager = {
        "decision_matrix": [
            {"persona": "空仓者", "action": "买入", "price_range": "133.16", "rationale": "回调到位分批买入"},
            {"persona": "持仓者", "action": "止损", "price_range": "跌破148.66", "rationale": "经理自拟止损线"},
            # 第五轮 Standards 原始反例：action/price_range 裸 8.5
            {"persona": "空仓者", "action": "买入", "price_range": "8.5", "rationale": "单价买入"},
        ]
    }
    view = build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=manager)
    rendered = render_markdown(view)
    # 规则行（方案点位）呈现；经理行的任意价格（含 8.5、148.66）不进入操作表
    assert "| T1-L | 空仓/未入场 | 首批入场 | 133.16 |" in rendered
    assert "| T1-SL | 已持仓（参考） | 止损 | 119.66 |" in rendered
    assert "148.66" not in rendered
    assert "8.5" not in rendered
    assert "回调到位分批买入" not in rendered  # 经理 rationale 不采信
    # 经理产物不再携带 decision_matrix（issue #116：输入残留剔除）
    assert "decision_matrix" not in view["manager"]


def test_plan_table_watch_only_shows_conditions_no_points():
    """观察方案（issue #116 迁移）：无点位行，经理自拟价不出现。"""
    dims = _dims()  # plan 默认无点位
    manager = {
        "decision_matrix": [
            {"persona": "空仓者", "action": "买入", "price_range": "100.5", "rationale": "自拟买点"},
        ]
    }
    view = build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=manager)
    rendered = render_markdown(view)
    assert "自拟买点" not in rendered
    assert "100.5" not in rendered
    assert "| T1-L |" not in rendered
    assert "| T1-SL |" not in rendered
    assert "未形成可执行点位方案，保留观察" in rendered


def test_prose_rejects_any_directive_price_including_reused_plan_levels():
    """终局语义：经理正文不承载执行价位——即使价格恰为方案点位（含第五轮反例「跌破35清仓」）。"""
    from src.schemas.report_schema import SniperPoints

    dims = _dims()
    dims["plan"] = dims["plan"].model_copy(
        update={"sniper_points": SniperPoints(ideal_buy=30.0, secondary_buy=28.0, stop_loss=24.0, take_profit=35.0)}
    )
    # issue #66 A.2：capital/technical 正文由研究员叙述强制给出；经理文本（含
    # 干净叙述）不再进入这两节，指令拒绝与干净叙述保留语义改在研究员叙述上验证。
    dims["capital"] = dims["capital"].model_copy(
        update={"narrative": "资金面正常描述：主力净流入，量比 1.5，现价 31.92。"}
    )
    manager = {
        "thesis_points": [
            {"header": "定性论点", "body": "赔率不足，按作战计划触发条件执行，等待量能确认。"},
            {"header": "复用论点", "body": "回落至 30 买入并在 24 止损，纪律执行。"},
        ],
        "money_paths": [
            {"name": "路径甲", "win_rate": "约50%", "playbook": "三季报验证后按计划触发执行，不追高。"},
            {"name": "路径乙", "win_rate": "约60%", "playbook": "30元买入，跌破35元清仓。"},  # 第五轮 P1 反例
        ],
        "section_narratives": {
            "technical": "技术形态上回调至30买入，跌破48止损；MACD 金叉。",
            "capital": "资金面正常描述：主力净流入，量比 1.5，现价 31.92。",
        },
        "executive_summary": "现价 31.92 观察，等待触发条件；按作战计划执行。",
    }
    view = build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=manager)
    rendered = render_markdown(view)
    # 执行价位（无论矛盾 48、角色错位 35、还是合法复用 30/24）一律不进入正文
    assert "跌破48" not in rendered and "跌破 48" not in rendered
    assert "跌破35" not in rendered and "跌破 35" not in rendered
    assert "回落至 30 买入" not in rendered
    assert "这是经理自拟" not in rendered
    assert "路径乙" not in rendered  # 反例路径丢弃
    # 定性路径（老形态 playbook）保全为待定事项行，名字随来源可定位
    assert "| 待定 | 路径甲（路径跟踪事项） | — | 三季报验证后按计划触发执行，不追高。 |" in rendered
    assert "按作战计划触发条件执行" in rendered  # 定性论点保留
    assert "量比 1.5" in rendered  # 研究员资金叙述（干净）照常渲染
    assert "MACD 金叉" not in rendered  # 技术节由研究员叙述强制，经理文本不进入


def test_price_recognition_edges():
    """第四/五轮 Standards：个位数单价（裸 8.5）、负价格、均线误提取。

    issue #114 后叙述清洗断言迁移到仍渲染的论点 body（同一守卫函数）；
    含指令的 executive_summary 不回流渲染出口由
    test_manager_execution_blocks_never_reenter_any_rendered_outlet 覆盖。
    """
    from src.schemas.report_schema import SniperPoints

    dims = _dims()
    dims["plan"] = dims["plan"].model_copy(
        update={"sniper_points": SniperPoints(ideal_buy=30.0, secondary_buy=28.0, stop_loss=24.0, take_profit=35.0)}
    )
    manager = {
        "thesis_points": [
            {"header": "技术结构", "body": "现价 31.92 观察，100日均线拐头，量比 1.5 正常。"},
            {"header": "负价格", "body": "挂单 -133.16 买入，异常价位。"},
            {"header": "裸单价", "body": "8.5 买入是经理自拟单价。"},
        ],
    }
    view = build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=manager)
    rendered = render_markdown(view)
    assert "100日均线拐头" in rendered  # 均线数字不误提取
    assert "量比 1.5" in rendered
    assert "异常价位" not in rendered  # 负价格条目丢弃
    assert "经理自拟单价" not in rendered  # 裸个位数单价（无"元"）同样拦下


# ---------------------------------------------------------------------------
# issue #115：赚钱路径核验事项并入「未来事件与跟踪」/ 表尾规则计划状态 / 风险指引
# ---------------------------------------------------------------------------


class _VerificationsLLM:
    """波 B 输出带 verifications 的 fake LLM；捕获出站消息供契约断言。"""

    def __init__(self, dims_have_calendar: bool):
        self.have_calendar = dims_have_calendar
        self.systems: list[str] = []
        self.facts: list[dict[str, Any]] = []

    def call_text(self, messages, **kwargs):
        self.systems.append(messages[0]["content"])
        self.facts.append(json.loads(messages[1]["content"]))
        if '"title_angle"' in self.systems[-1]:
            payload = {"title_angle": "协创数据订单验证", "section_titles": {}, "dim_verdicts": {}}
        elif '"worldview"' in self.systems[-1]:
            payload = {
                "section_narratives": {k: f"四段式论述{'内容' * 30}" for k in SECTION_FALLBACK_TITLES},
                "money_paths": [
                    {
                        "name": "长单验证驱动",
                        "win_rate": "约50%",
                        "playbook": "长单验收落地与收入确认口径为判断依据，观察收入弹性。",
                        "verifications": [
                            {"action": "年报披露后复核毛利率方向", "event_ref": 2 if self.have_calendar else 0},
                            {"action": "未挂事件号的核验", "event_ref": 99},
                        ],
                    },
                    {
                        "name": "应收质量复核",
                        "win_rate": "约40%",
                        "playbook": "应收账款与现金流匹配度为依据，需原文核验。",
                        "verifications": [{"action": "补核三季报原文应收款明细", "event_ref": 0}],
                    },
                ],
            }
        else:
            payload = {"section_narratives": {}}
        return type("R", (), {"content": json.dumps(payload, ensure_ascii=False)})()


def _dims_with_xiechuang_calendar() -> dict[str, Any]:
    """协创数据场景：两个已有日程事件（issue #115 验收场景 2）。"""
    from src.schemas.deep_research_dims import EventPlan

    dims = _dims()
    dims["intel"] = dims["intel"].model_copy(
        update={
            "event_calendar": [
                EventPlan(
                    event="大客户长单交付验收",
                    date="2026-12-20",
                    outcomes=["按期交付", "交付延期"],
                    plans=["对照公告核验交付进度"],
                ),
                EventPlan(event="年报披露", date="2027-04-30", outcomes=["净利兑现"], plans=[]),
            ]
        }
    )
    return dims


class TestPathVerificationsMergeIntoEventTracking:
    """issue #115：路径核验事项回指事件并入原行、精确去重、独立事项待定可查。"""

    def test_wave_b_contract_carries_calendar_refs_and_verifications(self):
        """成文契约：波 B 事实注入稳定事件编号，money_paths 增加 verifications 契约。"""
        llm = _VerificationsLLM(dims_have_calendar=True)
        out = generate_manager_writeup(llm, "协创数据", "300857", _dims_with_xiechuang_calendar(), [])
        wave_b_index = next(
            i for i, s in enumerate(llm.systems) if '"worldview"' in s and '"title_angle"' not in s
        )
        assert "verifications" in llm.systems[wave_b_index]
        assert "event_ref" in llm.systems[wave_b_index]
        assert llm.facts[wave_b_index]["event_calendar_ref"] == [
            {"ref": 1, "event": "大客户长单交付验收", "date": "2026-12-20"},
            {"ref": 2, "event": "年报披露", "date": "2027-04-30"},
        ]
        # 清洗后的路径带 verifications（形状清洗：action 文本 + int 编号）
        paths = {p["name"]: p for p in out["money_paths"]}
        assert paths["长单验证驱动"]["verifications"][0] == {
            "action": "年报披露后复核毛利率方向", "event_ref": 2,
        }
        # 越界编号保留原值交给渲染层判定（此处 99 越界 → 渲染为待定）
        assert paths["长单验证驱动"]["verifications"][1]["event_ref"] == 99

    def test_wave_b_contract_without_calendar_omits_ref_fact(self):
        """日历为空：不注入 event_calendar_ref，verifications 仍可输出（全走待定）。"""
        llm = _VerificationsLLM(dims_have_calendar=False)
        out = generate_manager_writeup(llm, "协创数据", "300857", _dims(), [])
        wave_b_index = next(
            i for i, s in enumerate(llm.systems) if '"worldview"' in s and '"title_angle"' not in s
        )
        assert "event_calendar_ref" not in llm.facts[wave_b_index]
        # verifications 契约照常清洗（形状合法的条目保留，编号留给渲染层判定）
        assert all(isinstance(p["verifications"], list) for p in out["money_paths"])
        assert out["money_paths"][1]["verifications"][0]["action"] == "补核三季报原文应收款明细"

    def test_merge_dedupe_and_pending_in_tracking_table(self):
        """协创场景渲染：映射动作并入原行、跨路径重复精确去重、独有事项待定单独可查。"""
        manager = {
            **_MANAGER,
            "money_paths": [
                {
                    "name": "长单验证驱动", "win_rate": "约50%",
                    "playbook": "长单验收落地与收入确认口径为判断依据，观察收入弹性。",
                    "verifications": [
                        {"action": "对照公告核验交付进度", "event_ref": 1},  # 与事件已有预案 exact 相同
                        {"action": "年报披露后复核毛利率方向", "event_ref": 2},
                    ],
                },
                {
                    "name": "应收质量复核", "win_rate": "约40%",
                    "playbook": "应收账款与现金流匹配度为依据，需原文核验。",
                    "verifications": [{"action": "补核三季报原文应收款明细", "event_ref": 0}],
                },
                {
                    "name": "重复路径", "win_rate": "约30%",
                    "playbook": "与长单路径同源，验证同一订单事实。",
                    "verifications": [{"action": "年报披露后复核毛利率方向", "event_ref": 2}],  # 跨路径重复
                },
            ],
        }
        view = build_view(
            "协创数据", "300857", "2026-11-28T22:45:00", [], _dims_with_xiechuang_calendar(), [],
            report_id="r115", manager=manager,
        )
        md = render_markdown(view)
        # issue #115 审查收敛：旧「三条赚钱路径」节消失
        assert "## 三条赚钱路径" not in md
        # 2 个事件 + 4 条待定（1 条无回指动作 + 3 条未与已呈现动作整条重复的 playbook）
        assert "### 未来事件与跟踪（6 个）" in md
        # 已映射动作并入原事件行；与已有预案 exact 相同 → 不重复出现
        assert md.count("对照公告核验交付进度") == 1
        assert md.count("年报披露后复核毛利率方向") == 1
        # 独有核验事项：待定行单独可查，来源路径可定位
        assert "| 待定 | 应收质量复核（路径跟踪事项） | — | 补核三季报原文应收款明细 |" in md
        # playbook 与已呈现动作非整条相同 → 各自保全（二轮审查：精确比对，不整块丢弃）
        assert "| 待定 | 长单验证驱动（路径跟踪事项） | — | 长单验收落地与收入确认口径为判断依据，观察收入弹性。 |" in md
        # 待定说明随表尾出现一次
        assert md.count("日期「待定」的「路径跟踪事项」行为独立核验事项") == 1

    def test_pending_without_calendar_keeps_independent_items(self):
        """有效核验事项存在而事件日历为空：独立待定事项保留在跟踪区（验收场景 2）。"""
        dims = _dims()  # 无日历
        manager = {
            **_MANAGER,
            "money_paths": [
                {
                    "name": "财报验证驱动", "win_rate": "约50%",
                    "playbook": "以披露的订单与成本数据验证判断。",
                    "verifications": [{"action": "补核最新一期财报现金流附注", "event_ref": 1}],  # 编号越界
                },
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], report_id="r116", manager=manager)
        md = render_markdown(view)
        assert "| 待定 | 财报验证驱动（路径跟踪事项） | — | 补核最新一期财报现金流附注 |" in md
        assert "日期「待定」的「路径跟踪事项」行为独立核验事项" in md

    def test_directive_in_verification_rejected_action_wise(self):
        """动作槽位守卫（issue #68 同款词表，含 T1-R/仓位）：指令动作逐条拒绝，
        同路径的有效证据与干净路径的核验事项保留（issue #115）。"""
        manager = {
            **_MANAGER,
            "money_paths": [
                {
                    "name": "带指令动作的路径", "win_rate": "约50%",
                    "playbook": "订单落地后验证收入弹性。",
                    "verifications": [{"action": "T1-R 触发后按计划右侧确认", "event_ref": 1}],
                },
                {
                    "name": "干净路径", "win_rate": "约40%",
                    "playbook": "以披露口径验证成本走势。",
                    "verifications": [{"action": "对照公告原文核验交付口径", "event_ref": 0}],
                },
                {
                    "name": "仓位指令路径", "win_rate": "约30%",
                    "playbook": "以披露口径验证成本走势。",
                    "verifications": [{"action": "核验后控制仓位在半仓以内", "event_ref": 0}],
                },
            ],
        }
        dims = _dims_with_xiechuang_calendar()
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], report_id="r117", manager=manager)
        md = render_markdown(view)
        # 指令动作（T1-R、仓位词）不出现在任何出口
        assert "T1-R 触发后按计划右侧确认" not in md
        assert "控制仓位在半仓以内" not in md
        # 干净路径的核验事项保留为独立待定事项
        assert "| 待定 | 干净路径（路径跟踪事项） | — | 对照公告原文核验交付口径 |" in md
        # 动作被全拒的路径：合格 playbook 保全为待定事项（不整块丢失）
        assert "| 待定 | 带指令动作的路径（路径跟踪事项） | — | 订单落地后验证收入弹性。 |" in md

    @pytest.mark.parametrize(
        "playbook, kept, dropped",
        [
            # 原定 P1：交易动作及其触发去掉，研究原义保留
            ("三季报毛利率≥33%右侧介入，持有至年报。看订单变现重估。",
             "看订单变现重估。", ["右侧介入", "持有至年报"]),
            # 触发与动作之间的逗号、分号、连接词属于同一条指令；以并列连接词或句读
            # 隔开的独立核验保留，顺序连接词引出的前置步骤与条件主语随指令去掉
            ("核验三季报原文；跌破20元，立即退出。", "核验三季报原文。", ["跌破20元", "立即退出"]),
            ("跌破20元，立即退出；复核年报披露后重估。", "复核年报披露后重估。", ["跌破20元", "立即退出"]),
            ("核验订单后站稳28元介入，复核年报披露后重估。", "复核年报披露后重估。", ["站稳28元介入", "核验订单后站稳"]),
            ("核验订单后持有至年报。", "", ["持有至年报", "核验订单后"]),
            ("站稳28元，立即介入。核验三季报原文。", "核验三季报原文。", ["站稳28元", "立即介入"]),
            ("核验订单后，若股价站稳28元，介入。", "核验订单。", ["站稳28元", "若股价", "介入"]),
            ("核验订单兑现且站稳28元介入。", "核验订单兑现。", ["站稳28元", "介入"]),
            ("核验订单，跌破20元；立即退出。", "核验订单。", ["跌破20元", "立即退出"]),
            # 无逗号的顺序前置步骤不是独立核验；同一动作的第一次出现是机构持仓研究、
            # 第二次才是指令（一次扫描找出全部区间）
            ("核验基金持有至年报的原因，随后持有至明年中报。",
             "核验基金持有至年报的原因。", ["随后持有至", "明年中报"]),
            # 指令区间对齐到所在并列子句，两侧由并列连词引出的独立事实保留（持有期限、
            # 仓位比例仍是同一动作的部分）；连词随被删子句去掉
            ("跌破20元立即退出以及北美订单尚未验收。", "北美订单尚未验收。", ["立即退出", "以及"]),
            ("在28元重新建仓以及订单待核对。", "订单待核对。", ["重新建仓"]),
            ("建议持有至明年中报以及北美订单尚未验收。", "北美订单尚未验收。", ["持有至"]),
            ("加仓至4%且北美订单尚未验收。", "北美订单尚未验收。", ["加仓至4%"]),
            ("跌破20元立即退出且北美订单尚未验收且跌破18元立即退出。", "北美订单尚未验收。", ["立即退出"]),
            # 带价格的机构历史事实不是指令；动作承接前一分句主语的持有描述是研究
            ("该基金已在28元卖出。", "该基金已在28元卖出。", []),
            ("公司上季度在28元买入。", "公司上季度在28元买入。", []),
            ("控股股东在28元重新建仓。", "控股股东在28元重新建仓。", []),
            ("该基金解禁且持有至年报披露。", "该基金解禁且持有至年报披露。", []),
            # 动作后的括注逐个按成对括号判定：独有研究保留（含嵌套事实、相邻参数括注的
            # 任意顺序），只描述已知简短执行参数的随动作去掉，不按前缀吞证据
            ("跌破20元立即退出（北美订单尚未验收）。", "北美订单尚未验收。", ["立即退出"]),
            ("在28元重新建仓（北美订单尚未验收）。", "北美订单尚未验收。", ["重新建仓"]),
            ("跌破20元立即退出（北美订单尚未验收）且年报尚未取得。", "（北美订单尚未验收）且年报尚未取得。", ["立即退出"]),
            ("立即卖出并清仓（北美订单尚未验收）。", "北美订单尚未验收。", ["立即卖出", "清仓"]),
            ("立即卖出（在北美交付的订单尚未验收）。", "在北美交付的订单尚未验收。", ["立即卖出"]),
            ("立即卖出（仅按收盘价）（北美订单尚未验收）。", "北美订单尚未验收。", ["立即卖出", "仅按收盘价"]),
            ("立即卖出（北美订单尚未验收）（仅按收盘价）。", "北美订单尚未验收。", ["立即卖出", "仅按收盘价"]),
            ("立即卖出（北美订单尚未验收（抽样单据待获取））。", "北美订单尚未验收（抽样单据待获取）。", ["立即卖出"]),
            ("立即卖出（按收盘价估算的大宗交易折价已收窄）。", "按收盘价估算的大宗交易折价已收窄。", ["立即卖出"]),
            ("立即卖出（在28元成交的是基金原有仓位）。", "在28元成交的是基金原有仓位。", ["立即卖出"]),
            # 串联动作：前一子句从开头起是读者指令时，紧跟并列连词之后、单独看符合现有动作/
            # 期限结构的下一动作承接同一指令语境；带主语的历史行为不构成指令语境
            ("北美订单尚未验收，跌破20元立即止损并清仓。", "北美订单尚未验收。", ["立即止损", "清仓"]),
            ("买入并持有至年报且北美订单尚未验收。", "北美订单尚未验收。", ["持有至年报"]),
            ("该基金在28元买入并持有至年报。", "该基金在28元买入并持有至年报。", []),
            # 括注整条移除后不留孤立的连词；全角句点与其他句读共用同一基础常量
            ("北美订单尚未验收且（立即退出）。", "北美订单尚未验收。", ["立即退出", "且。"]),
            ("北美订单尚未验收．立即退出。", "北美订单尚未验收。", ["立即退出"]),
            # 整句切分只在括号外进行：括注里的句读不拆散括注，指令照常清理、事实保留
            ("北美订单尚未验收（立即卖出。），抽样单据待获取。", "北美订单尚未验收，抽样单据待获取。", ["立即退出"]),
            ("立即卖出（北美订单尚未验收。抽样单据待获取）。", "北美订单尚未验收。抽样单据待获取。", ["立即退出", "待获取）"]),
            ("立即卖出（北美订单尚未验收（抽样单据待获取。应在28元卖出））且四季报仍待复核。",
             "（北美订单尚未验收（抽样单据待获取））且四季报仍待复核。", ["立即卖出", "28元"]),
            # 读者指令状态只沿相邻连续动作传递：遇到带主语的第三方动作就断开；连词后带
            # 引导词的动作是明确指令，其后相邻的裸动作与持有期限（可带空格）一并承接
            ("跌破20元立即退出且该基金已买入并持有至年报。", "该基金已买入并持有至年报。", ["立即退出"]),
            ("跌破20元立即退出且该基金当日止损并清仓。", "该基金当日止损并清仓。", ["立即退出"]),
            ("北美订单尚未验收且立即卖出并清仓并持有至2026年 年报披露。", "北美订单尚未验收。", ["立即卖出", "清仓", "持有至"]),
            # 被核验的是基金/股东等第三方行为的客观事实时不是持有指令（读者自己的前置核验才是）
            ("核验基金解禁后持有至2026年 年报披露。", "核验基金解禁后持有至2026年 年报披露。", []),
            ("核验股东减持后持有至年报。", "核验股东减持后持有至年报。", []),
            # 执行参数括注内的括注是纯时间附注时仍随动作去掉；掺有独有研究时整条算研究
            ("立即卖出（仅按收盘价（14:55后））（北美订单尚未验收）。", "北美订单尚未验收。", ["立即卖出", "按收盘价", "14:55"]),
            ("立即卖出（仅按收盘价（北美订单尚未验收））。", "仅按收盘价（北美订单尚未验收）。", ["立即卖出"]),
            # 括注按最外层成对范围处理：嵌套括注里的父级祈使不漏，括注内描述执行参数的
            # 从属内容不作为新建议；父句独立研究保留；规则提示条款由表尾统一说明
            ("总评分50分（立即卖出（执行时段上午））且北美订单尚未验收。", "总评分50分，北美订单尚未验收。", ["立即卖出"]),
            ("四季报仍待复核（立即退出（仅按收盘价）），北美订单尚未验收。", "四季报仍待复核，北美订单尚未验收。", ["立即退出"]),
            ("总评分50分（立即卖出全部持仓）且订单仍未验收。", "总评分50分，订单仍未验收。", ["立即卖出", "且订单"]),
            ("总评分50分（跌破20元立即卖出）且订单仍未验收。", "总评分50分，订单仍未验收。", ["立即卖出", "且订单"]),
            ("操作条件以本报告规则作战计划为准；核对季度订单。", "核对季度订单。", ["操作条件以"]),
            # 分隔空格后的核验前导仍引出持有指令
            ("关税仍未落地， 核验订单后持有至年报。", "关税仍未落地。", ["持有至年报"]),
            # 无条件执行、明确仓位百分比；issue #39 终局语义：旧稿不承载执行价位
            ("核验订单落地，随后清仓。", "核验订单落地。", ["清仓"]),
            ("立即卖出。", "", ["立即卖出"]),
            ("加仓至4%。", "", ["加仓至4%"]),
            ("30元买入，跌破35元清仓。", "", ["30元买入", "跌破35元清仓"]),
            # 交易动词带常见宾语/口令、触发后的「建议」、仓库固定路径语句，与句段起首的
            # 操作标签/模拟交易点位：动作及伴随触发一起去掉，核验保留（issue #39 终局语义）
            ("核验三季报原文；跌破20元，立即卖出全部持仓。", "核验三季报原文。", ["跌破20元", "卖出全部持仓"]),
            ("核验订单；跌破20元，无条件退出。", "核验订单。", ["跌破20元", "无条件退出"]),
            ("核验订单，跌破20元，执行止损纪律。", "核验订单。", ["跌破20元", "执行止损纪律"]),
            ("核验订单，跌破20元，建议退出。", "核验订单。", ["跌破20元", "建议退出"]),
            # 并列连词是触发与动作之间至多一个的连接 token，其后仍可接原有的价位、引导词
            # 与句读；动作前有第三方主体的仍是研究
            ("核验订单；跌破20元，并在20元清仓。", "核验订单。", ["跌破20元", "在20元清仓"]),
            ("核验订单；跌破20元，同时重新建仓。", "核验订单。", ["跌破20元", "重新建仓"]),
            ("核验订单；跌破20元，并立即清仓。", "核验订单。", ["跌破20元", "立即清仓"]),
            ("核验股价跌破20元，并且基金是否退出前十大股东。", "核验股价跌破20元，并且基金是否退出前十大股东。", []),
            ("跌破止损位无条件执行。", "", ["跌破止损位", "无条件执行"]),  # phase_dim 固定语句
            ("核验三季报原文；首批28元，补仓26元，止损24元，止盈35元。",
             "核验三季报原文。", ["首批28元", "补仓26元", "止损24元", "止盈35元"]),
            ("核验新增订单，建议持有至明年中报。", "核验新增订单。", ["持有至明年中报"]),
            # 研究对象、否定与是否、业务领域描述、陈述主体的历史持仓、买方卖方角色原文保全
            ("核验基金持有至年报的原因。", "核验基金持有至年报的原因。", []),
            ("核验解禁后基金持有至年报的意愿。", "核验解禁后基金持有至年报的意愿。", []),
            ("核验股价跌破20元后基金是否退出前十大股东。", "核验股价跌破20元后基金是否退出前十大股东。", []),
            ("核验首批交付。", "核验首批交付。", []),
            ("毛利率跌破28%则不介入，复核年报披露后重估。", "毛利率跌破28%则不介入，复核年报披露后重估。", []),
            ("公司突破专利壁垒后介入新市场，核验订单落地。", "公司突破专利壁垒后介入新市场，核验订单落地。", []),
            ("大股东减持至4%。", "大股东减持至4%。", []),
            ("股东以12.5元买入。", "股东以12.5元买入。", []),
            ("卖方评级上调至买入，买方调研增加。", "卖方评级上调至买入，买方调研增加。", []),
            # 公司历史价格（标签不在句段起首）、带主语的持仓历史、数字内的千分位原文保全
            ("核对公司实际卖出价格：28元，跟踪订单。", "核对公司实际卖出价格：28元，跟踪订单。", []),
            ("该基金随后持有至年报披露。", "该基金随后持有至年报披露。", []),
            # 「…后」只在前面是读者自己的核验步骤时才算祈使；第三方主语的事件不算
            ("该基金解禁后持有至年报披露。", "该基金解禁后持有至年报披露。", []),
            ("担保敞口为1,500.5万元，建议核验担保期限。", "担保敞口为1,500.5万元，建议核验担保期限。", []),
        ],
    )
    def test_playbook_execution_spans_stripped_research_kept(self, playbook, kept, dropped):
        """issue #115 复审（三轮）：旧 playbook 是自然语言研究，只按明确执行模式去掉
        指令区间——触发与动作之间的标点、连接词不断开，被拒句段之外的原文保留；
        不用结构化动作槽的裸词守卫。真实 build_view→Markdown 断言。"""
        manager = {**_MANAGER, "money_paths": [{"name": "路径甲", "win_rate": "约50%", "playbook": playbook}]}
        dims = _dims_with_xiechuang_calendar()
        md = render_markdown(build_view(
            "协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], report_id="r117b", manager=manager,
        ))
        event_table = md.split("## 三、走势")[1].split("## 四、")[0]
        rows = [line for line in event_table.split("\n") if "路径甲（路径跟踪事项）" in line]
        assert rows == ([f"| 待定 | 路径甲（路径跟踪事项） | — | {kept} |"] if kept else [])
        for text in dropped:
            assert text not in md

    @pytest.mark.parametrize(
        "text",
        [
            "跌破20元" + "、" * 22 + "。",
            "跌破" + "并且" * 22 + "。",
            "跌破20元" + "，" * 60 + "。",
            "核验订单后" + "投资者应" * 22 + "核对新公告",
        ],
    )
    def test_trigger_glue_stays_bounded_without_action(self, text):
        """触发词之后只有重复的连接句读/并列连词/祈使引导词而没有动作时，守卫原文返回且
        耗时有界：22 个连续「、」/「并且」在重叠分支回归时实测 1.7–2.2 秒，22 个连续
        「投资者应」在持有粗匹配的重复分支回归时实测 0.7 秒（阈值 1 秒可判失败，又不让
        回归长时间挂起），当前远低于 0.1 毫秒；纯逗号是新旧共有的连接句读，作为较长对照。"""
        import time

        from src.deep_research_dims.manager_writeup import research_text

        started = time.perf_counter()
        assert research_text(text) == (text, False)
        assert time.perf_counter() - started < 0.5

    @pytest.mark.parametrize(
        "content, historical, facts",
        [
            # 无主体的动作命中从引文开头起归属主体；读者指令之后的动作不再归属
            ("卖出全部持仓", False, ["卖出全部持仓"]),
            ("减仓至4%", False, ["减仓至4"]),
            ("买入300股。合同尚未验收。", False, ["买入"]),
            ("北美订单尚未验收。立即买入300股。", False, []),
            ("合同尚未验收，立即买入300股", False, []),
            ("建议立即退出。合同尚未验收。", False, []),
            # 触发→动作与明示读者的命中永不归属（嵌套引号操作数、同一句段的并列连词同样）
            ("若股价跌破20元并立即买入300股", True, []),
            ("卖出全部持仓及投资者应立即买入300股", True, ["卖出全部持仓"]),
            ("减持至4%并且投资者应立即清仓", True, ["减持至4"]),
            ("投资者应立即买入300股。境外订单尚未验收。立即清仓。", True, []),
            # 谓语链只在主体带历史语境时经已知连接成分续接
            ("买入300股，随后卖出全部持仓", True, ["买入", "随后卖出全部持仓"]),
            ("买入300股，随后卖出全部持仓", False, ["买入"]),
            ("买入300股并随后卖出全部持仓", True, ["买入", "随后卖出全部持仓"]),
            ("买入300股，卖出全部持仓", True, ["买入"]),
            ("卖出全部持仓；若跌破20元，立即清仓。", True, ["卖出全部持仓"]),
            # 模式自身引导词段的显式祈使不归属：持有指令的 lead 命名组（核验前置段之后的
            # 祈使引导，整串开头重匹配看不到）、价位之后的整段引导（含多 token 与既有
            # 「重新」修饰）；无显式祈使的副词命中仍归主体（对照）
            ("核验基金解禁后投资者宜随后持有至年报", True, []),
            ("核验基金解禁后建议持有至年报", True, []),
            ("20元建议买入", False, []),
            ("20元建议立即买入", True, []),
            ("20元投资者应随后买入", True, []),
            ("20元建议重新买入", True, []),
            ("20元买入", False, ["20元买入"]),
            ("30元重新买入", False, ["30元重新买入"]),
        ],
    )
    def test_actor_quote_predicate_chain_owns_only_its_own_actions(self, content, historical, facts):
        """机构主体引文的归属以共享候选命中为单位：引文开头承接主体的动作命中是该主体的
        行为；触发→动作与带明确祈使头的命中是读者指令并终结其后的归属；续接只在主体带
        历史语境时成立（同一句段的并列连词之后，或下一句段以顺承连接词起头）。"""
        from src.deep_research_dims.manager_writeup import actor_fact_spans

        assert [content[left:right] for left, right in actor_fact_spans(content, historical)] == facts

    @pytest.mark.parametrize(
        "text, masked",
        [
            ("券商历史评级从“持有”上调为“买入”", "券商历史评级从“▢▢”上调为“▢▢”"),
            ("券商历史评级由「买入」降至「持有」", "券商历史评级由「▢▢」降至「▢▢」"),
            ("券商去年将该公司评级下调至“卖出”", "券商去年将该公司评级下调至“▢▢”"),
            ("评级是“买入”", "评级是“▢▢”"),
            ("参考券商评级后的操作是“买入”", "参考券商评级后的操作是“买入”"),
            ("财务风险评分通过后行动为“卖出”", "财务风险评分通过后行动为“卖出”"),
            ("若业绩超预期则“买入”", "若业绩超预期则“买入”"),
            # 完整评级槽右边界：槽体整体是一个评级标签才豁免——数量/持仓文字与指令
            # 操作数不豁免（裸标签后须跳过空白再判分隔/结束）
            ("评级为“买入300股”", "评级为“买入300股”"),
            ("评级为买入300股", "评级为买入300股"),
            ("评级为买入 300股", "评级为买入 300股"),
            ("券商将历史评级下调至“卖出全部持仓”", "券商将历史评级下调至“卖出全部持仓”"),
            ("核验券商历史评级由“持有”上调为“买入300股”", "核验券商历史评级由“▢▢”上调为“买入300股”"),
            ("评级为买入，维持观察", "评级为▢▢，维持观察"),
            # 槽闭合后的外部右边界（引号槽与裸标签同一判定）：槽尾之后须是结束、分隔
            # 标点或评级迁移连接词，文字延续（含括号内数量/持仓文字）不是评级引用
            ("评级为“买入”300股", "评级为“买入”300股"),
            ("评级为“卖出”全部持仓", "评级为“卖出”全部持仓"),
            ("评级为买入（300股）", "评级为买入（300股）"),
            ("评级为“买入”，仍需核对合同", "评级为“▢▢”，仍需核对合同"),
            ("评级为“买入”（维持评级）", "评级为“▢▢”（维持评级）"),
            ("评级为“买入”（2025年年报口径），继续核验", "评级为“▢▢”（2025年年报口径），继续核验"),
            ("评级为“买入”（全部持仓），继续核验", "评级为“买入”（全部持仓），继续核验"),
            # 括注切段后含已知操作参数段（第一段参数加独立执行片段）不豁免
            ("评级为“卖出”（全部持仓，分两批）", "评级为“卖出”（全部持仓，分两批）"),
            ("评级为“买入”（300股，分两批）", "评级为“买入”（300股，分两批）"),
            # 槽后经已知并列/转折连词独立续接的子句是另一条语句，标签照常豁免；
            # 连词之后的独立执行动作不属标签，检测照常覆盖；连词之后首个分段仍是
            # 已知操作参数时槽没有闭合（连接词不能把操作参数转成独立事实）
            ("券商评级为“买入”且维持原目标价", "券商评级为“▢▢”且维持原目标价"),
            ("券商评级为“买入”并维持原目标价", "券商评级为“▢▢”并维持原目标价"),
            ("券商评级为买入且维持原目标价", "券商评级为▢▢且维持原目标价"),
            ("券商评级为“买入”但下调目标价", "券商评级为“▢▢”但下调目标价"),
            ("券商评级为“买入”，且维持原目标价", "券商评级为“▢▢”，且维持原目标价"),
            ("评级为“买入”且立即卖出", "评级为“▢▢”且立即卖出"),
            ("评级为“卖出”并分两批", "评级为“卖出”并分两批"),
            ("评级为“卖出”且只按收盘价", "评级为“卖出”且只按收盘价"),
            ("评级为“卖出”，只按收盘价", "评级为“卖出”，只按收盘价"),
            ("评级为“卖出”但只按收盘价", "评级为“卖出”但只按收盘价"),
            ("评级为“卖出”但是分两批", "评级为“卖出”但是分两批"),
            ("评级为“卖出”（全部持仓并分两批）", "评级为“卖出”（全部持仓并分两批）"),
            # 真句界之后的文字是新语句：价格事实不附着到前一句的评级槽，标签照常豁免
            ("券商评级为“买入”。20元，是去年四季度的高点。",
             "券商评级为“▢▢”。20元，是去年四季度的高点。"),
        ],
    )
    def test_rating_citation_covers_bounded_predicates_and_transitions(self, text, masked):
        """评级引用遮蔽（情报结构化条目与终读同一助手）：标签前的评级谓语与有界评级迁移
        两端的标签都是引用；评级语境之外的标签命令与泛称的「…后的操作是」不遮蔽。"""
        from src.deep_research_dims.manager_writeup import _mask_rating_citations

        assert _mask_rating_citations(text) == masked

    def test_rule_hint_clause_stated_once_in_footer_across_action_sources(self):
        """复审（六轮补充）：「操作条件以本报告规则作战计划为准」由事件表尾注说明一次——
        日历预案、经理核验与旧 playbook 三种行动来源只剔同源提示条款，同条独有核验
        与事件本身保留（协创数据回放中 6 个事件重复该提示）。"""
        from src.schemas.deep_research_dims import EventPlan

        hint = "操作条件以本报告规则作战计划为准"
        dims = _dims()
        dims["plan"] = TestRealPlanRuleEntry116()._real_plan(100.0, 95.0, ma20=94.0)
        dims["intel"] = dims["intel"].model_copy(update={"event_calendar": [
            EventPlan(event="财报披露", date="2026-11-20", plans=[f"核对公告原文。{hint}。"]),
            EventPlan(event="动态复核", date="待定", plans=[hint]),
        ]})
        manager = {**_MANAGER, "money_paths": [{
            "name": "核验路径", "playbook": f"{hint}；核对季度订单。",
            "verifications": [{"event_ref": 1, "action": f"核验收货金额；{hint}。"}],
        }]}
        md = render_markdown(build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=manager))
        section = md.split("## 三、走势")[1].split("## 四、")[0]
        rows = [line for line in section.split("\n") if line.startswith("|")]
        assert all("操作条件以" not in line for line in rows), rows
        assert section.count("操作条件以报告规则作战计划为准") == 1
        for item in ("财报披露", "动态复核", "核对公告原文", "核验收货金额", "核对季度订单"):
            assert item in section, item

    def test_rule_hint_filter_keeps_number_punctuation_and_synonym_merge(self):
        """复审（七、八轮）：规则提示过滤复用括号/数字安全的分段（半角分号、半角逗号与
        全角句点同样隔离提示，1,500.5 不被切开）；过滤后补句号的核验动作、同一事件自带的
        同义预案都按既有比较键归一合并（保留第一条原文），表尾只说明一次。"""
        from src.schemas.deep_research_dims import EventPlan

        hint = "操作条件以本报告规则作战计划为准"
        dims = _dims()
        dims["plan"] = TestRealPlanRuleEntry116()._real_plan(100.0, 95.0, ma20=94.0)
        dims["intel"] = dims["intel"].model_copy(update={"event_calendar": [
            EventPlan(event="财报披露", date="2026-11-20", plans=[
                f"核对公告原文;{hint};复核季报订单。", f"核对收货款1,500.5元,{hint}。",
                f"核对季报原文．{hint}", "核验收货金额", f"复核收货金额；{hint}。",
            ]),
        ]})
        manager = {**_MANAGER, "money_paths": [{
            "name": "核验路径", "verifications": [{"event_ref": 1, "action": f"复核收货金额；{hint}。"}],
        }]}
        section = render_markdown(build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=manager))
        section = section.split("## 三、走势")[1].split("## 四、")[0]
        assert section.count("操作条件以报告规则作战计划为准") == 1 and hint not in section
        assert section.count("收货金额") == 1
        for item in ("核对公告原文", "复核季报订单", "核对收货款1,500.5元", "核对季报原文"):
            assert item in section, item

    @pytest.mark.parametrize("trading", [True, False], ids=["trading", "closed"])
    def test_event_columns_drop_current_rule_mirror_and_keep_ratings(self, trading):
        """第十九轮：事件两列在采纳阶段按情报守卫整条拒绝独立指令并披露（含评级引用遮蔽），
        采纳阶段没有同报告规则上下文；渲染阶段只按 build_view 同一份规则文本去掉与当前
        报告阶段决策/规则计划同源的原文及依附部分——与经理内容、终读同一入口，独有证据、
        顺序、日期与已采纳的评级引用逐字保留，不跑第二套通用守卫；规则原文仍由规则作战
        计划表承载，公开载荷不变。真实 phase builder + _parse_intel → build_view → Markdown。"""
        from datetime import date
        from unittest.mock import patch

        from src.agent.deep_research.orchestrator import _parse_intel
        from src.deep_research_dims import phase_dim
        from src.deep_research_dims.context import SharedContext

        with (
            patch.object(phase_dim, "is_market_open", return_value=trading),
            patch.object(phase_dim, "infer_market_phase", return_value=phase_dim.MarketPhase.INTRADAY),
            patch.object(phase_dim, "get_effective_trading_date", return_value=date(2026, 11, 20)),
        ):
            decision = phase_dim.build_phase_dim(SharedContext("300398", "飞凯材料", "2026-11-20"))
        plan = TestRealPlanRuleEntry116()._real_plan(100.0, 95.0, ma20=94.0)
        action, volume = decision.phase.immediate_action, decision.phase.watch_conditions[0]
        fact, verification, rating = "北美订单仍未验收", "核对实际验收日期", "买入（评级）"
        parsed, _ = _parse_intel({"event_calendar": [{
            "event": "订单验收", "date": "2026-11-20",
            "plans": [f"{verification}；{action}。", volume, rating],
            "outcomes": [f"{fact}；{action}。", volume, f"{rating}；{action}。"],
        }]}, 1)
        # 采纳载荷不变：阶段决策原文与评级原样进入两列
        assert parsed.event_calendar[0].plans == [f"{verification}；{action}。", volume, rating]
        assert parsed.event_calendar[0].outcomes == [f"{fact}；{action}。", volume, f"{rating}；{action}。"]
        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(update={"event_calendar": parsed.event_calendar})
        dims["plan"], dims["phase"] = plan, decision
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [])
        md = render_markdown(view)
        section = md.split("## 三、走势")[1].split("## 四、")[0]
        row = next(line for line in section.split("\n") if "订单验收" in line and line.startswith("|"))
        cells = row.split("|")
        # 两列去掉当前规则镜像后只留独有证据与评级（逐字），顺序与日期保留
        assert cells[3].strip() == f"1. {fact}。<br>2. {rating}。"
        assert cells[4].strip() == f"1. {verification}。<br>2. {rating}"
        assert "2026-11-20" in row and action not in section and volume not in section
        # 规则原文仍由规则作战计划表承载；渲染过滤不改写公开载荷
        assert md.count(plan.position_strategy.entry_plan) == 1
        assert view["phase"].phase.immediate_action == action

    @pytest.mark.parametrize("plan_state", ["points", "skipped"])
    def test_event_columns_share_rule_hint_cleanup_with_accurate_footer(self, plan_state):
        """第二十轮：日历应对预案与可能结果共用同一成文清理——去掉当前规则镜像后同样去掉
        由表尾说明一次的规则提示，提示随附的独有事实与已采纳的评级逐字保留；表尾按规则
        计划实际状态如实说明（有效点位指向规则作战计划表，未选如实写未生成），两列不再
        与表尾各说一遍。真实 _parse_intel → build_view → Markdown。"""
        from src.agent.deep_research.orchestrator import _parse_intel

        hint = "操作条件以本报告规则作战计划为准"
        result, verification, rating = "经营现金流较上年增长17%", "核对年报现金流原件", "买入（评级）"
        parsed, _ = _parse_intel({"event_calendar": [{
            "event": "年报", "date": "2027-04-30",
            "outcomes": [hint, f"{result}；{hint}", f"{rating}；{hint}"],
            "plans": [hint, f"{verification}；{hint}"],
        }]}, 1)
        dims = _dims()
        dims["plan"] = TestRealPlanRuleEntry116()._real_plan(100.0, 95.0, ma20=94.0)
        if plan_state == "skipped":
            dims["plan"] = dims["plan"].model_copy(update={"status": "skipped"})
        dims["intel"] = dims["intel"].model_copy(update={"event_calendar": parsed.event_calendar})
        md = render_markdown(build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, []))
        section = md.split("## 三、走势")[1].split("## 四、")[0]
        # 提示条款两列都去掉，只随附的独有事实与评级留下（顺序、日期保留）
        assert hint not in md
        row = next(line for line in section.split("\n") if "2027-04-30" in line and line.startswith("|"))
        cells = row.split("|")
        assert cells[3].strip() == f"1. {result}。<br>2. {rating}。"
        assert cells[4].strip() == f"1. {verification}。"
        # 表尾按规则计划实际状态只说明一次
        if plan_state == "points":
            assert section.count("操作条件以报告规则作战计划为准") == 1
            assert "未选择生成规则计划" not in section
        else:
            assert "本报告未选择生成规则计划" in section
            assert "操作条件以报告规则作战计划为准" not in section

    def test_verification_merges_only_unique_clauses_into_event(self):
        """复审（第十轮，#115）：并入同一事件的结构化核验与日历预案按句读条款比对——完全
        重复的条目不再并入（含仅核验动词不同），部分重复只并入剩余独有条款，无重复时原文
        并入；事件日期与结果不变。"""
        from src.schemas.deep_research_dims import EventPlan

        dims = _dims_with_xiechuang_calendar()
        dims["intel"] = dims["intel"].model_copy(update={"event_calendar": [
            EventPlan(event="年报披露", date="2027-04-30", outcomes=["净利润增长"],
                      plans=["核验年报毛利率方向", "对照年报核对担保余额"]),
        ]})
        manager = {**_MANAGER, "money_paths": [{"name": "路径甲", "verifications": [
            {"event_ref": 1, "action": "核验年报毛利率方向；核对现金流期末附注"},
            {"event_ref": 1, "action": "复核年报毛利率方向"},
            {"event_ref": 1, "action": "跟踪年报披露后的分红安排"},
        ]}]}
        md = render_markdown(build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], manager=manager))
        section = md.split("## 三、走势")[1].split("## 四、")[0]
        row = next(line for line in section.split("\n") if "年报披露" in line and line.startswith("|"))
        assert row.split("|")[4].strip().replace("<br>", " ") == (
            "1. 核验年报毛利率方向 2. 对照年报核对担保余额 3. 核对现金流期末附注。 4. 跟踪年报披露后的分红安排"
        )
        assert "| 净利润增长 |" not in section  # 结果列按原渲染（<br> 连接）呈现，此处只确认行未被拆散
        assert "净利润增长" in row and "2027-04-30" in row

    def test_clause_dedupe_shared_across_calendar_structured_and_playbook(self):
        """第十一轮：三种事件核验来源共用顺序条款去重——日历自带两条复合动作之间的
        同义重复、单条结构化核验里的同义重复、结构化已呈现条款在同路径旧 playbook 的
        部分复述，都只留唯一项；不同日历事件各自保留，原日期与结果不变。"""
        from src.schemas.deep_research_dims import EventPlan

        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(update={"event_calendar": [
            EventPlan(event="年报", date="2026-11-20", outcomes=["披露正常"], plans=[
                "核验年报毛利率方向；核对现金流期末附注", "复核年报毛利率方向",
            ]),
            EventPlan(event="交流会", date="2026-11-23", outcomes=["指引不变"],
                      plans=["核验年报毛利率方向"]),
        ]})
        manager = {**_MANAGER, "money_paths": [{"name": "旧路径", "verifications": [
            {"event_ref": 1, "action": "核验总资产；复核总资产；核对现金流期末附注"},
        ], "playbook": "复核总资产；核查北美订单验收进度"}]}
        md = render_markdown(build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], manager=manager))
        section = md.split("## 三、走势")[1].split("## 四、")[0]
        assert section.count("年报毛利率方向") == 2  # 两个日历事件各自保留
        # 日历与结构化并流、同条同义重复、旧 playbook 部分复述各只留唯一项；
        # playbook 独有条款（北美订单）保留为待定行
        assert all(section.count(term) == 1 for term in ("现金流期末附注", "总资产", "北美订单验收进度"))
        assert "2026-11-20" in section and "披露正常" in section

    def test_conditional_clause_atomic_and_surviving_punctuation(self):
        """第十一轮复审：三来源共用的比较边界把逗号以内的条件+动作视为一个条款——
        已有同动作时条件句不被摘掉谓词留成残句，整条原文保留为待定；去重幸存条款
        自身的终止句读保留（问号不改句号）。第十二轮：种子与候选同一原子入口——
        同一事件日历与经理都写同一条件版只呈现一次，经理无条件版与日历条件版两种
        适用情形各自保留；问句条款在末条之前自己的句读不被降成分号。"""
        from src.schemas.deep_research_dims import EventPlan

        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(update={"event_calendar": [
            EventPlan(event="订单评审", date="2026-11-20", outcomes=["按期"],
                      plans=["若投产顺延，核对订单交期"]),
        ]})
        manager = {**_MANAGER, "money_paths": [
            {"name": "订单跟踪", "verifications": [{"event_ref": 1, "action": "核对订单交期"}]},
            {"name": "产能条件", "playbook": "若越南工厂投产顺延，核对订单交期"},
            {"name": "回款复核", "verifications": [{"event_ref": 1, "action": "复核年度营收"}],
             "playbook": "复核年度营收；是否已完成回款？"},
            {"name": "同条件并入", "verifications": [
                {"event_ref": 1, "action": "若投产顺延，核对订单交期"},
                {"event_ref": 1, "action": "复核年度营收；是否已完成回款？核对客户合同。"},
            ]},
        ]}
        md = render_markdown(build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], manager=manager))
        section = md.split("## 三、走势")[1].split("## 四、")[0]
        # 条件+动作原子条款与已有「核对订单交期」比较后整体独有：整条保留为待定，不残句
        assert "若越南工厂投产顺延，核对订单交期" in section
        assert "若越南工厂投产顺延。" not in md
        # 幸存条款自己的问号保留，不改写成句号
        assert "是否已完成回款？" in section
        assert "是否已完成回款。" not in md
        # 种子与候选同一原子键：日历条件版与经理相同条件版只一次（不再拆两键重复）；
        # 经理无条件版与日历条件版各自保留，不被吞掉
        assert section.count("若投产顺延，核对订单交期") == 1
        row = next(line for line in section.split("\n") if "订单评审" in line and line.startswith("|"))
        plans = row.split("|")[4].strip().replace("<br>", " ")
        assert plans.count("若投产顺延，核对订单交期") == 1
        assert "核对订单交期" in plans
        # 问句条款在末条之前保留自己的句读（不被降成分号），独立陈述用分号排版
        assert "是否已完成回款？核对客户合同。" in plans
        assert "是否已完成回款；" not in plans

    @pytest.mark.parametrize("source", ["calendar", "structured", "playbook"])
    def test_conditional_synonym_key_and_rule_hint_breaks_condition_atom(self, source):
        """第十三轮：条件+动作仍是一个比较单位——条件留在同一个键里，只有条件之后动作
        开头的已知核验同义动词参与归一（「若投产顺延，核验订单交期」与「若投产顺延，
        核对订单交期」同一事件只留一次），有条件与无条件各自保留；规则提示在条件原子
        拼接时按精确形态断开。日历经真实 _parse_intel 采纳后成文，经理结构化核验与
        旧 playbook 同入口。"""
        from src.agent.deep_research.orchestrator import _parse_intel

        condition, hint = "若越南工厂投产顺延", "操作条件以本报告规则作战计划为准"
        verified = f"{condition}，核验订单交期"
        added = f"{condition}，复核订单交期，{hint}。"
        pure = f"若工厂交接，{hint}。"
        plans = [verified] + ([added, pure] if source == "calendar" else [])
        verifications = [{"event_ref": 1, "action": "核对订单交期"}]
        path = {"name": "订单跟踪", "verifications": verifications}
        if source == "structured":
            verifications += [{"event_ref": 1, "action": added}, {"event_ref": 1, "action": pure}]
        elif source == "playbook":
            # 旧 playbook 与本路径已采纳的核验比对（含同条件的另一动词写法）
            verifications.append({"event_ref": 1, "action": f"{condition}，核对订单交期"})
            path["playbook"] = added + pure
        intel, _ = _parse_intel({"event_calendar": [
            {"event": "订单评审", "date": "2026-11-20", "outcomes": ["按期"], "plans": plans},
        ]}, 1)
        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(update={"event_calendar": intel.event_calendar})
        md = render_markdown(build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [],
                                        manager={**_MANAGER, "money_paths": [path]}))
        section = md.split("## 三、走势")[1].split("## 四、")[0]
        # 同条件仅动词不同的动作只留一次；无条件版与条件版两种适用情形各自保留
        assert section.count(condition) == 1, (source, section)
        assert section.count("订单交期") == 2, (source, section)
        assert hint not in section and "若工厂交接" not in section, (source, section)

    @pytest.mark.parametrize("source", ["calendar", "structured", "playbook"])
    @pytest.mark.parametrize("text, kept", [
        # 规则提示专有的裸条件随提示一起取掉；已带核验的原子保留完整的条件+动作
        ("若工厂交接，{hint}。", ""),
        ("若越南工厂投产顺延，复核回款账期，{hint}。", "若越南工厂投产顺延，复核回款账期。"),
        # 提示之后另起新条件是独立条款：没有核验的前条件连提示一起删，已带核验的
        # 前条件照常结束，不把前一个专属提示的条件加给后一条
        ("若工厂交接，{hint}，若延迟披露，核验订单交期", "若延迟披露，核验订单交期。"),
        ("若越南工厂投产顺延，复核回款账期，{hint}，若延迟披露，核验订单交期。",
         "若越南工厂投产顺延，复核回款账期；若延迟披露，核验订单交期。"),
        # 后续没有新条件且仍是逗号接动作时才继承原条件
        ("若工厂交接，{hint}，核对订单交期。", "若工厂交接，核对订单交期。"),
        ("若越南工厂投产顺延，核对订单交期，{hint}，跟踪回款。",
         "若越南工厂投产顺延，核对订单交期，跟踪回款。"),
        # 旧 playbook 两段各带提示：第一段保全，第二段的专有条件不串入
        ("若越南工厂投产顺延，复核回款账期，{hint}。若工厂交接，{hint}。",
         "若越南工厂投产顺延，复核回款账期。"),
        # 已带动作的原子遇下一条自己起新条件即结束（无论其前是否跳过提示）：
        # 首动作承接条件，新条件及其核验是独立条款
        ("若工厂交接，{hint}，核对公告原文，若延迟披露，核验订单交期。",
         "若工厂交接，核对公告原文；若延迟披露，核验订单交期。"),
    ])
    def test_rule_hint_after_condition_across_action_sources(self, text, kept, source):
        """第十四轮：规则提示在条件原子拼接时断开——条件后只带提示时两者一起取掉，
        已带核验的原子保留完整的条件+动作；提示之后另起新条件时是独立条款，后续没有
        新条件且仍是逗号接动作时才继承原条件。日历、经理结构化核验与旧 playbook 三来源
        经真实 _parse_intel 采纳与 build_view→Markdown 成文。"""
        from src.agent.deep_research.orchestrator import _parse_intel

        hint = "操作条件以本报告规则作战计划为准"
        entry = {"event": "订单评审", "date": "2026-11-20", "outcomes": ["按期"], "plans": []}
        path = {"name": "订单跟踪", "verifications": []}
        if source == "calendar":
            entry["plans"] = [text.format(hint=hint)]
        elif source == "structured":
            path["verifications"].append({"event_ref": 1, "action": text.format(hint=hint)})
        else:
            path["playbook"] = text.format(hint=hint)
        intel, _ = _parse_intel({"event_calendar": [entry]}, 1)
        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(update={"event_calendar": intel.event_calendar})
        md = render_markdown(build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [],
                                        manager={**_MANAGER, "money_paths": [path]}))
        if source == "playbook":
            # 旧 playbook 独占的条款保全为一行待定；全部取掉时不留行
            rows = [line for line in md.split("\n") if "订单跟踪（路径跟踪事项）" in line]
            assert rows == ([f"| 待定 | 订单跟踪（路径跟踪事项） | — | {kept} |"] if kept else []), md
        else:
            section = md.split("## 三、走势")[1].split("## 四、")[0]
            row = next(line for line in section.split("\n") if "订单评审" in line and line.startswith("|"))
            assert row.split("|")[4].strip() == (f"1. {kept}" if kept else "—"), row
        assert hint not in md

    @pytest.mark.parametrize("after_hint", [True, False], ids=["after-hint", "plain"])
    @pytest.mark.parametrize("source", ["calendar", "structured", "playbook"])
    def test_condition_atom_ends_at_next_condition_without_duplicate(self, source, after_hint):
        """第十五轮：已带动作的原子遇到下一条自己起新条件即结束（无论其前是否跳过
        规则提示）——新条件及其核验是独立条款，与同一事件已有的同条件核验按同一键
        比较、不再把后核验重复一遍；没有独立新条件的后续核验照旧并入同一原子。
        日历、经理结构化核验与旧 playbook 经真实 _parse_intel 采纳与 build_view→Markdown。"""
        from src.agent.deep_research.orchestrator import _parse_intel

        hint = "操作条件以本报告规则作战计划为准"
        shown = "若延迟披露，核验订单交期"
        lead = f"若工厂交接，{hint}，" if after_hint else "若工厂交接，"
        entry = {"event": "订单评审", "date": "2026-11-20", "outcomes": ["按期"], "plans": [shown]}
        path = {"name": "订单跟踪", "verifications": []}
        if source == "calendar":
            entry["plans"].append(f"{lead}核对公告原文，{shown}。")
        elif source == "structured":
            path["verifications"].append({"event_ref": 1, "action": f"{lead}核对公告原文，{shown}。"})
        else:
            # 旧 playbook 只与本路径已采纳的核验比对
            path["verifications"].append({"event_ref": 1, "action": shown})
            path["playbook"] = f"{lead}核对公告原文，{shown}。"
        intel, _ = _parse_intel({"event_calendar": [entry]}, 1)
        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(update={"event_calendar": intel.event_calendar})
        md = render_markdown(build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [],
                                        manager={**_MANAGER, "money_paths": [path]}))
        section = md.split("## 三、走势")[1].split("## 四、")[0]
        row = next(line for line in section.split("\n") if "订单评审" in line and line.startswith("|"))
        plans = row.split("|")[4].strip().replace("<br>", " ")
        # 同一事件已有的同条件核验只出现一次；首动作保留为独立条款（事件行或待定行）
        assert plans.startswith("1. 若延迟披露，核验订单交期") and md.count(shown) == 1, (source, md)
        if source == "playbook":
            assert plans == "1. 若延迟披露，核验订单交期", plans
            assert "| 待定 | 订单跟踪（路径跟踪事项） | — | 若工厂交接，核对公告原文。 |" in md, md
        else:
            assert plans == "1. 若延迟披露，核验订单交期 2. 若工厂交接，核对公告原文。", plans
            assert "订单跟踪（路径跟踪事项）" not in md
        assert md.count("若工厂交接，核对公告原文") == 1 and hint not in md

    @pytest.mark.parametrize("text, accepted", [
        # 主体自己出材料的定语（可带体标记「过」）是读者指令：有无「是否」都拒绝，
        # 明确祈使与显式投资者引导仍优先
        ("核验该基金在去年披露过的增持公告后随后继续持有至年报", False),
        ("核验该基金在去年披露过的增持公告后仍应持有至年报", False),
        ("核验该基金是否在公司发布的回购公告后投资者需随后持有至年报", False),
        ("核验该基金在公司发布的回购公告后仍应持有至年报披露", False),
        # 材料由独立发布方（公司）出具、查的是主体何时持有：有无「是否」都保留
        ("核验该基金是否在公司发布的回购公告后仍持有至下一次年报披露", True),
        ("核验该基金在公司发布的回购公告后仍持有至年报披露", True),
        # 「已」可独立出现；发布者就是主体本身、或只是日期修饰里的机构字面时不算独立
        ("核验该基金已在去年发布的公告后继续持有至年报", False),
        ("核验该基金在去年由该基金披露过的增持公告后随后继续持有至年报", False),
        ("核验该基金在股东大会后发布的公告后继续持有至年报", False),
        ("核验该基金已在公司发布的回购公告后仍持有至年报披露", True),
        ("核验该基金在公司去年披露过的回购公告后仍持有至年报披露", True),
        ("核验该基金在其他股东披露过的公告后仍持有至年报", True),
        ("核验该基金在其他基金披露过的公告后仍持有至年报", True),
        # 绑定最终材料的动词：内层时间参照里的发布者不算；外层真实独立发布方保留
        ("核验该基金在公司发布的回购公告后由该基金披露的增持公告后继续持有至年报", False),
        ("核验该基金在去年发布的预披露公告后继续持有至年报", False),
        ("核验该基金在去年公司发布的回购公告后仍持有至年报披露", True),
        ("核验该基金在公司发布的回购公告后由其他基金披露的增持公告后仍持有至年报披露", True),
        # 普通日期读完整年月日与 ISO 日期；同一主体在明确日期发布材料后继续持有仍拒绝
        ("核验该基金在公司2025年3月15日发布的回购公告后仍持有至年报披露", True),
        ("核验该基金在公司2025-03-15发布的回购公告后仍持有至年报披露", True),
        ("核验该基金在2025年3月15日由该基金披露的增持公告后继续持有至年报", False),
    ])
    def test_material_owner_vs_independent_publisher_across_entrypoints(self, text, accepted):
        """第十七轮：同一「在/于」构式里区分主体 own 的核验材料与独立发布的时间参照，
        五个实际入口成对一致——情报预案与可能结果采纳（_parse_intel 两列）、终读结论、
        经理结构化核验与旧 playbook 经 build_view→Markdown。"""
        from src.agent.deep_research.orchestrator import _parse_intel

        intel, _ = _parse_intel({"event_calendar": [
            {"event": "年报", "date": "2026-11-20", "plans": [text], "outcomes": [text]},
        ]}, 1)
        assert intel.event_calendar[0].plans == ([text] if accepted else [])
        assert intel.event_calendar[0].outcomes == ([text] if accepted else [])
        final = render_markdown(build_view("协创数据", "300857", "2026-11-28T22:45:00", [], _dims(), [],
                                           final_conclusion=f"{text}。"))
        conclusion = final.split("## 一、结论")[1].split("## 二、盘面")[0]
        assert (text in conclusion) is accepted
        for source in ("verifications", "playbook"):
            path = {"name": "持有参照复核"}
            if source == "verifications":
                path["verifications"] = [{"event_ref": 0, "action": text}]
            else:
                path["playbook"] = text
            md = render_markdown(build_view("协创数据", "300857", "2026-11-28T22:45:00", [], _dims(), [],
                                            manager={**_MANAGER, "money_paths": [path]}))
            assert (text in md) is accepted, (source, md)

    def test_verification_action_keeps_strong_guard_on_same_boundary(self):
        """结构化核验是动作槽：沿用裸词强守卫（保留文本里仍带指令即整条拒绝），并从
        同一执行指令边界保留独立核验；payload 与事件表同一净化出处。"""
        manager = {
            **_MANAGER,
            "money_paths": [
                {"name": "混合核验", "verifications": [{"action": "核验三季报原文；跌破20元，立即退出。", "event_ref": 0}]},
                {"name": "纯指令核验", "verifications": [{"action": "核验订单，跌破20元；立即退出。", "event_ref": 0}]},
                {"name": "持有指令核验", "verifications": [{"action": "核验新增订单，建议持有至明年中报。", "event_ref": 0}]},
                {"name": "槽位词核验", "verifications": [{"action": "核验后控制仓位在半仓以内", "event_ref": 0}]},
            ],
        }
        view = build_view(
            "协创数据", "300857", "2026-11-28T22:45:00", [], _dims_with_xiechuang_calendar(), [],
            report_id="r117c", manager=manager,
        )
        md = render_markdown(view)
        assert [path["verifications"] for path in view["money_paths"]] == [
            [{"action": "核验三季报原文。", "event_ref": 0}], [{"action": "核验订单。", "event_ref": 0}],
            [{"action": "核验新增订单。", "event_ref": 0}], [],
        ]
        assert "| 待定 | 混合核验（路径跟踪事项） | — | 核验三季报原文。 |" in md
        assert "| 待定 | 纯指令核验（路径跟踪事项） | — | 核验订单。 |" in md
        for text in ("跌破20元", "立即退出", "半仓"):
            assert text not in md

    @pytest.mark.parametrize(
        "text, kept, hit",
        [
            ("核验心血管介入器械集采进度", "核验心血管介入器械集采进度", False),
            ("核验基金是否持有至解禁期", "核验基金是否持有至解禁期", False),
            ("突破后不介入", "突破后不介入", False),
            ("核验股价跌破20元后基金是否退出前十大股东", "核验股价跌破20元后基金是否退出前十大股东", False),
            ("券商给予32元买入评级", "券商给予32元买入评级", False),
            ("连续放量后再介入", "", True),
            ("回踩28元介入", "", True),
            ("核验后跌破20元立即退出", "", True),
            ("跌破止损位无条件执行", "", True),
            ("核对公司实际卖出价格：28元，跟踪订单", "核对公司实际卖出价格：28元，跟踪订单", False),
            ("该基金随后持有至年报披露", "该基金随后持有至年报披露", False),
            # 机构动作研究：动作前有主语，不是句段起首的祈使
            ("该基金随后清仓", "该基金随后清仓", False),
            ("该基金解禁后清仓", "该基金解禁后清仓", False),
            ("大股东增持后卖出", "大股东增持后卖出", False),
            ("核验订单后持有至年报", "", True),
            ("核验订单后立即持有至年报", "", True),
            ("随后持有至明年中报", "", True),
            ("该基金解禁后持有至年报披露", "该基金解禁后持有至年报披露", False),
            # 第十一轮复审：明确读者指令优先于事实判断，判断只绑定持有之前的核验
            # 前置段；「是否」修饰第三方行为不限字数走事实；明确动作与并列承接
            # 共用同一命中有效性判定，承接的客观核验随指令剥离保留
            ("核验基金解禁后建议持有至年报", "", True),
            ("核验公告后建议持有至基金解禁后披露", "", True),
            ("核验基金解禁后投资者应持有至年报披露", "", True),
            ("核验基金解禁后发布的公告后继续持有至年报披露", "", True),
            # 第十二轮：主语锚定——材料开头（公告中…的描述）、「的公告」截断主谓与
            # 材料化行为同判为指令；真主语「在/于」时间结构直达持有属事实；
            # 「应当/应该/应」与建议同一限定判定，「仍」只作事实承接标志
            ("核验公告中基金是否解禁的描述后继续持有至年报披露", "", True),
            ("核验该基金是否已解禁的公告后继续持有至年报", "", True),
            ("核验该基金在锁定期结束后仍持有至年报披露",
             "核验该基金在锁定期结束后仍持有至年报披露", False),
            ("核验基金解禁后应当持有至年报", "", True),
            ("核验基金解禁后仍持有至年报", "核验基金解禁后仍持有至年报", False),
            # 第十三轮：「后」与持有之间的整段引导词是修饰词叠加明确祈使（仍应/仍建议/
            # 就应当）才是指令；材料只认已知尾名，「公司的锁定期结束后」不截断主谓，
            # 「大股东」是紧跟核验动词的直接主体
            ("核验基金解禁后仍应持有至年报", "", True),
            ("核验基金解禁后仍建议持有至年报", "", True),
            ("核验基金解禁后就应当持有至年报", "", True),
            ("核验该基金是否在公司的锁定期结束后持有至年报披露",
             "核验该基金是否在公司的锁定期结束后持有至年报披露", False),
            ("核验大股东在锁定期结束后仍持有至年报披露",
             "核验大股东在锁定期结束后仍持有至年报披露", False),
            # 第十四轮：显式「投资者」引导（投资者+应/宜/需/要/可）在粗匹配与明确祈使
            # 判定共用同一段规则，裸「宜/可」不扩大；最后一个「后」之前以已知材料尾名
            # 收尾即是材料（「最新公告」），期限末尾不是材料
            ("核验基金解禁后投资者宜持有至年报", "", True),
            ("核验基金解禁后投资者需持有至年报", "", True),
            ("核验基金解禁后投资者要持有至年报", "", True),
            ("核验基金解禁后投资者可持有至年报", "", True),
            ("核验基金解禁后宜持有至年报", "核验基金解禁后宜持有至年报", False),
            ("核验该基金是否已解禁的最新公告后继续持有至年报", "", True),
            # 第十五轮：核验宾语与引导词由命中命名组捕获，引导词「随后」自身含「后」
            # 不再截断判定；明确主体后的「在/于/是否在/是否于」是主体行为的时间结构
            # （材料名作时间锚也保留），与「是否已解禁的…公告」核验材料路径区分
            ("核验该基金是否已解禁的公告后随后继续持有至年报", "", True),
            ("核验该基金是否已解禁的最新公告后随后继续持有至年报", "", True),
            ("核验基金是否已解禁后投资者宜随后持有至年报", "", True),
            ("核验基金解禁后随后持有至年报披露", "核验基金解禁后随后持有至年报披露", False),
            ("核验该基金是否在公司发布回购公告后持有至年报披露",
             "核验该基金是否在公司发布回购公告后持有至年报披露", False),
            ("立即买入并核验该基金是否在公司发布回购公告后持有至年报披露",
             "核验该基金是否在公司发布回购公告后持有至年报披露", True),
            # 「在/于」时间结构成对区分：出材料动词加「的」引出材料（主体修饰核验材料）
            # 是指令；「公司发布最新的回购公告」是公司出材料的事件，是否/非是否两形
            # 都是主体何时持有的时间从句，不因句中出现「的」而误删
            ("核验该基金在限售期结束后发布的增持公告后继续持有至年报", "", True),
            ("核验该基金在去年发布的公告后继续持有至年报", "", True),
            ("核验该基金是否在公司发布最新的回购公告后持有至年报披露",
             "核验该基金是否在公司发布最新的回购公告后持有至年报披露", False),
            ("核验该基金在公司发布最新的回购公告后仍持有至年报披露",
             "核验该基金在公司发布最新的回购公告后仍持有至年报披露", False),
            # 第十七轮：同一「在/于」构式里区分主体 own 的材料与独立发布的时间参照——
            # 出材料动词可带体标记（披露过的）；材料由主体自己出具时有无「是否」都是
            # 指令，材料由独立发布方（公司）出具时有无「是否」都是主体何时持有的事实；
            # 明确祈使与显式投资者引导仍优先；「是否已在/于」同样识别
            ("核验该基金在去年披露过的增持公告后随后继续持有至年报", "", True),
            ("核验该基金在去年披露过的增持公告后仍应持有至年报", "", True),
            ("核验该基金是否在公司发布的回购公告后投资者需随后持有至年报", "", True),
            ("核验该基金在公司发布的回购公告后仍应持有至年报披露", "", True),
            ("核验该基金是否已在去年发布的公告后继续持有至年报", "", True),
            ("核验该基金是否在公司发布的回购公告后仍持有至下一次年报披露",
             "核验该基金是否在公司发布的回购公告后仍持有至下一次年报披露", False),
            ("核验该基金在公司发布的回购公告后仍持有至年报披露",
             "核验该基金在公司发布的回购公告后仍持有至年报披露", False),
            ("核验该基金是否已在公司发布最新的回购公告后持有至年报披露",
             "核验该基金是否已在公司发布最新的回购公告后持有至年报披露", False),
            # 「已」可独立出现在「在/于」之前：独立发布方的时间参照保留，主体自出材料仍是指令
            ("核验该基金已在公司发布的回购公告后仍持有至年报披露",
             "核验该基金已在公司发布的回购公告后仍持有至年报披露", False),
            ("核验该基金已在去年发布的公告后继续持有至年报", "", True),
            # 发布者就是核验主体本身不算独立发布方；带「其他」限定的同类发布者明确不同；
            # 独立发布方后可带普通时间词
            ("核验该基金在去年由该基金披露过的增持公告后随后继续持有至年报", "", True),
            ("核验该基金在其他基金披露过的公告后仍持有至年报",
             "核验该基金在其他基金披露过的公告后仍持有至年报", False),
            ("核验该基金在该基金披露过的增持公告后随后继续持有至年报", "", True),
            ("核验该基金在公司去年披露过的回购公告后仍持有至年报披露",
             "核验该基金在公司去年披露过的回购公告后仍持有至年报披露", False),
            # 明确发布者须整体匹配：日期修饰与角色短语里的机构字面不是发布者
            ("核验该基金在股东大会后发布的公告后继续持有至年报", "", True),
            ("核验该基金在作为公司股东披露过的增持公告后继续持有至年报", "", True),
            ("核验该基金在其他股东披露过的公告后仍持有至年报",
             "核验该基金在其他股东披露过的公告后仍持有至年报", False),
            # 绑定最终材料的动词：内层时间参照里的发布者不算最终材料的发布者；明确祈使
            # 仍优先；材料名里的动词（预披露公告）不是另一个定语标记；年月连续的日期
            ("核验该基金在公司发布的回购公告后由该基金披露的增持公告后继续持有至年报", "", True),
            ("核验该基金在该基金发布的增持公告后由公司披露的回购公告后仍应持有至年报披露", "", True),
            ("核验该基金在去年发布的预披露公告后继续持有至年报", "", True),
            ("核验该基金在去年公司发布的回购公告后仍持有至年报披露",
             "核验该基金在去年公司发布的回购公告后仍持有至年报披露", False),
            ("核验该基金在公司2025年3月发布的回购公告后仍持有至年报披露",
             "核验该基金在公司2025年3月发布的回购公告后仍持有至年报披露", False),
            ("核验该基金在该基金发布的增持公告后由公司披露的回购公告后仍持有至年报披露",
             "核验该基金在该基金发布的增持公告后由公司披露的回购公告后仍持有至年报披露", False),
            ("核验该基金在公司发布的回购公告后由其他基金披露的增持公告后仍持有至年报披露",
             "核验该基金在公司发布的回购公告后由其他基金披露的增持公告后仍持有至年报披露", False),
            # 普通日期按分组件读完整年月日、去年接月日与 ISO 日期；发布方前的完整日期不必
            # 带「由」；同一主体在明确日期发布材料后继续持有仍是指令，显式祈使优先
            ("核验该基金在公司2025年3月15日发布的回购公告后仍持有至年报披露",
             "核验该基金在公司2025年3月15日发布的回购公告后仍持有至年报披露", False),
            ("核验该基金在2025年3月15日公司发布的回购公告后仍持有至年报披露",
             "核验该基金在2025年3月15日公司发布的回购公告后仍持有至年报披露", False),
            ("核验该基金在公司去年12月15日发布的回购公告后仍持有至年报披露",
             "核验该基金在公司去年12月15日发布的回购公告后仍持有至年报披露", False),
            ("核验该基金在公司2025-03-15发布的回购公告后仍持有至年报披露",
             "核验该基金在公司2025-03-15发布的回购公告后仍持有至年报披露", False),
            ("核验该基金在2025年3月15日由该基金披露的增持公告后继续持有至年报", "", True),
            ("核验该基金在公司2025年3月15日发布的回购公告后仍应持有至年报披露", "", True),
            ("核验该基金是否在限制期满后仍持有至年报披露",
             "核验该基金是否在限制期满后仍持有至年报披露", False),
            ("核验该基金是否在法定限售股份正式解禁后持有至年报披露",
             "核验该基金是否在法定限售股份正式解禁后持有至年报披露", False),
            ("立即买入并核验基金解禁后持有至年报披露", "核验基金解禁后持有至年报披露", True),
            ("立即买入并核验订单后持有至年报", "", True),
            # 触发与第一个 token 之间允许空格（真实 builder 的规则文本形态）
            ("跌破 94.0 立即止损", "", True),
            ("请立即退出", "", True),
            ("建议在28元重新建仓", "", True),
            ("总评分50分（请立即退出）", "总评分50分", True),
            ("关税仍未落地， 核验订单后持有至年报", "关税仍未落地。", True),
            ("该基金已在28元卖出", "该基金已在28元卖出", False),
            ("核验基金解禁后持有至2026年 年报披露", "核验基金解禁后持有至2026年 年报披露", False),
            ("公司上季度在28元买入", "公司上季度在28元买入", False),
            ("控股股东在28元重新建仓", "控股股东在28元重新建仓", False),
            ("订单与加仓至4%", "订单", True),
            ("北美订单尚未验收．立即退出", "北美订单尚未验收。", True),
            ("立即卖出（在28元成交的是基金原有仓位）", "在28元成交的是基金原有仓位", True),
            # 动作后括注按句段切段判定参数：各段全是已知操作参数才随动作整条删除；
            # 参数段之后跟着独立事实的括注保留证据（剥外层括号）；动作经连接词衔接的
            # 附属参数只延伸到连续参数前缀——本段另有指令命中时前缀同样消费（同一批
            # 删除范围完成字符串与区间两个输出），真句界之后的文字是新语句不附着
            ("建议立即清仓（全部持仓，分两批）。", "", True),
            ("建议立即清仓（全部持仓，北美订单尚未验收）。", "全部持仓，北美订单尚未验收。", True),
            ("建议立即卖出并分两批且合同尚未验收。", "合同尚未验收。", True),
            ("建议立即卖出，只按收盘价且合同尚未验收且建议买入50股。", "合同尚未验收。", True),
            ("建议立即卖出，。20元，是去年四季度的高点。", "20元，是去年四季度的高点。", True),
        ],
    )
    def test_research_text_execution_boundary(self, text, kept, hit):
        """终读与旧 playbook 共用的自由文本边界：只认明确执行模式，不以裸词全局匹配。"""
        from src.deep_research_dims.manager_writeup import research_text

        assert research_text(text) == (kept, hit)


class TestEventPlanFollowNoteStates:
    """issue #115 验收 3：表尾按规则计划实际状态说明一次。"""

    def _note(self, plan) -> str:
        from src.deep_research_dims.manager_writeup import plan_has_valid_points
        from src.deep_research_dims.render import _event_plan_follow_note

        return _event_plan_follow_note(plan, plan_has_valid_points(plan))

    def test_valid_points_point_to_rule_plan(self):
        from src.schemas.report_schema import SniperPoints

        dims = _dims()
        dims["plan"] = dims["plan"].model_copy(
            update={"sniper_points": SniperPoints(ideal_buy=30.0, secondary_buy=28.0, stop_loss=24.0, take_profit=35.0)}
        )
        note = self._note(dims["plan"])
        assert "操作条件以报告规则作战计划为准" in note
        assert "规则作战计划表" in note
        assert "未生成有效规则计划" not in note

    def test_watch_only_plan_points_to_watch_conditions(self):
        dims = _dims()  # 默认 plan：status ok、无点位
        note = self._note(dims["plan"])
        assert "仅有观察条件" in note
        assert "未生成有效规则计划" not in note

    def test_skipped_plan_states_actual_status(self):
        dims = _dims()
        dims["plan"] = dims["plan"].model_copy(update={"status": "skipped"})
        note = self._note(dims["plan"])
        assert "未选择生成规则计划" in note
        assert "未生成有效规则计划" in note  # 兼容既有披露断言
        assert "不含交易点位" in note

    def test_degraded_plan_states_actual_status(self):
        dims = _dims()
        dims["plan"] = dims["plan"].model_copy(update={"status": "degraded", "degraded_reason": "日线不足"})
        note = self._note(dims["plan"])
        assert "未完整完成" in note
        assert "未生成有效规则计划" in note

    def test_missing_plan_keeps_disclosure(self):
        assert "未生成有效规则计划" in self._note(None)


class TestRiskFallbackGuidance:
    """issue #115 验收 4：仅有消息面风险清单时，风险节给分项指引，原文只在消息面一份。"""

    def _md_with_alerts(self) -> str:
        from src.schemas.report_schema import Intelligence

        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(
            update={"intelligence": Intelligence(risk_alerts=["股东高位减持公告", "原料价格上行"])}
        )
        view = build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=_MANAGER)
        return render_markdown(view)

    def test_risk_section_guides_to_intel_without_duplicating_text(self):
        md = self._md_with_alerts()
        risk_section = md.split("## 四、风险矩阵")[1].split("## 五、评分表")[0]
        assert "股东高位减持公告" not in risk_section and "原料价格上行" not in risk_section
        assert "消息面详析" in risk_section
        assert "2 条" in risk_section
        assert "未生成风险矩阵" in risk_section

    def test_alert_text_kept_once_in_intel_section(self):
        md = self._md_with_alerts()
        assert md.count("股东高位减持公告") == 1
        intel_section = md.split("### 消息面详析")[1].split("### ")[0]
        assert "股东高位减持公告" in intel_section
        assert "风险警报" in intel_section

    def test_empty_alerts_keep_placeholder(self):
        dims = _dims()  # 无 intelligence
        view = build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=_MANAGER)
        md = render_markdown(view)
        assert "（情报维度未产出风险条目，本节为占位）" in md


class TestReviewCounterexamples115:
    """issue #115 独立审查反例收敛：老形态保全/逐事件去重/状态先行/走势重复。"""

    def test_old_form_playbook_only_kept_as_pending(self):
        """反例 1：老形态路径只含 playbook → 旧节消失，合格 playbook 保全为待定事项。"""
        manager = {
            **_MANAGER,
            "money_paths": [
                {"name": "财报验证驱动", "win_rate": "约50%",
                 "playbook": "以披露的订单落地与成本数据验证判断，观察收入弹性。"},
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], _dims(), [], report_id="r118", manager=manager)
        md = render_markdown(view)
        assert "## 三条赚钱路径" not in md
        assert "| 待定 | 财报验证驱动（路径跟踪事项） | — | 以披露的订单落地与成本数据验证判断，观察收入弹性。 |" in md

    def test_new_form_with_verifications_does_not_repeat_playbook(self):
        """反例 1：新形态共存（playbook + verifications）→ 核验入表，playbook 不重复输出。"""
        from src.schemas.deep_research_dims import EventPlan

        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(
            update={"event_calendar": [EventPlan(event="年报披露", date="2027-04-30", plans=[])]}
        )
        playbook = "年报披露后以披露口径复核增长方向，判断依据为成本走势。"
        manager = {
            **_MANAGER,
            "money_paths": [
                {"name": "财报验证驱动", "win_rate": "约50%", "playbook": playbook,
                 "verifications": [{"action": "年报披露后复核毛利率方向", "event_ref": 1}]},
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], report_id="r119", manager=manager)
        md = render_markdown(view)
        assert "## 三条赚钱路径" not in md
        assert "年报披露后复核毛利率方向" in md  # 核验动作并入事件行
        # 二轮审查：playbook 与动作非整条相同 → 含独有文本整条保全为待定
        assert f"| 待定 | 财报验证驱动（路径跟踪事项） | — | {playbook} |" in md

    def test_same_action_text_kept_per_event_not_globally_dropped(self):
        """反例 2：全局去重吞同文异事件 → 每个事件各自精确去重，两行各自保留。"""
        from src.schemas.deep_research_dims import EventPlan

        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(
            update={
                "event_calendar": [
                    EventPlan(event="一季报披露", date="2026-04-30", outcomes=[], plans=["核验利润兑现节奏"]),
                    EventPlan(event="年报披露", date="2027-04-30", outcomes=[], plans=[]),
                ]
            }
        )
        manager = {
            **_MANAGER,
            "money_paths": [
                {"name": "年度复核", "win_rate": "约40%", "playbook": "年度增长以披露口径复核。",
                 "verifications": [{"action": "核验利润兑现节奏", "event_ref": 2}]},
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], report_id="r120", manager=manager)
        md = render_markdown(view)
        assert md.count("核验利润兑现节奏") == 2  # 事件 1 原预案 + 事件 2 并入，各自保留

    def test_slot_vocabulary_allows_research_context_and_keeps_t1_guard(self):
        """协调者反例：「核验首批交付及订单兑现进度」是有效核验（首批/兑现为研究
        语境）不得误删；对照 T1-R 真交易编号仍逐条拒绝。"""
        manager = {
            **_MANAGER,
            "money_paths": [
                {"name": "交付核验路径", "win_rate": "约50%",
                 "playbook": "交付落地后以公告口径确认收入弹性。",
                 "verifications": [{"action": "核验首批交付及订单兑现进度", "event_ref": 0}]},
                {"name": "交易编号路径", "win_rate": "约40%",
                 "playbook": "订单披露后核对客户结构变化。",
                 "verifications": [{"action": "T1-R 触发后按计划右侧确认", "event_ref": 0}]},
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], _dims(), [], report_id="r121", manager=manager)
        md = render_markdown(view)
        # 研究语境动作放行（待定保留）
        assert "| 待定 | 交付核验路径（路径跟踪事项） | — | 核验首批交付及订单兑现进度 |" in md
        # 二轮审查：playbook 与动作非整条相同 → 保全为待定（不整块丢弃）
        assert "| 待定 | 交付核验路径（路径跟踪事项） | — | 交付落地后以公告口径确认收入弹性。 |" in md
        # 真交易编号仍拒；同路径合格 playbook 保全
        assert "T1-R 触发后按计划右侧确认" not in md
        assert "| 待定 | 交易编号路径（路径跟踪事项） | — | 订单披露后核对客户结构变化。 |" in md

    def test_risk_footer_reaffirms_conclusion_not_trade(self):
        """反例 3：风险矩阵尾注不再把研究反证触发变作交易执行。"""
        manager = {
            **_MANAGER,
            "risk_matrix": [
                {"risk": "原料价格上行", "impact": "成本上行压缩毛利", "trigger": "原料披露价格高于已披露区间"},
            ],
        }
        view = build_view("fixture", "300260", "2026-10-13", [], _dims(), [], manager=manager)
        md = render_markdown(view)
        assert "按操作日志的风控线执行" not in md
        assert "先复核上文结论是否还成立" in md
        assert "交易执行条件不在本表，以报告规则作战计划为准" in md

    def _worldview_md(self, narrative: str, reason: str) -> str:
        dims = _dims()
        dims["scenarios"] = dims["scenarios"].model_copy(
            update={"status": "degraded", "degraded_reason": reason, "narrative": narrative}
        )
        view = build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=_MANAGER)
        return render_markdown(view).split("## 三、走势")[1].split("## 四、")[0]

    def test_worldview_narrative_suppressed_when_repeating_degraded_lead(self):
        """反例 4：回退叙事与降级注记重复同一主因（含依赖后缀形态）→ 只留注记一处。"""
        reason = "暂缺机构目标价。主缺口及受影响章节：缺少可追溯目标价，情景、结论与信号因此受限"
        section = self._worldview_md("暂缺机构目标价", reason)
        assert section.count("暂缺机构目标价") == 1  # 只在降级注记主因处
        assert "资料说明" in section
        assert "主缺口及受影响章节" in section  # 后缀随注记保留

    def test_worldview_unique_narrative_kept_alongside_note(self):
        """反例 4：独有叙事与主因不同 → 叙事照常渲染，注记主因保留。"""
        reason = "暂缺机构目标价。主缺口及受影响章节：缺少可追溯目标价，情景、结论与信号因此受限"
        section = self._worldview_md("情景独有叙述：回调至支撑后放量企稳。", reason)
        assert "情景独有叙述：回调至支撑后放量企稳。" in section
        assert section.count("暂缺机构目标价") == 1


class TestSecondRoundCounterexamples115:
    """issue #115 二轮审查实证：数字调仓模式 / mixed playbook / 多句主因。"""

    def test_slot_directive_pattern_rejects_numeric_rebalance(self):
        """真实报告对照：「首批交付/兑现」放行，「增持至4%」与 T1-R 拒绝。"""
        from src.deep_research_dims.manager_writeup import _action_carries_directive

        assert not _action_carries_directive("核验首批交付及订单兑现进度")
        assert _action_carries_directive("增持至4%")
        assert _action_carries_directive("减持到 5%")
        assert _action_carries_directive("T1-R 触发后按计划右侧确认")
        # 词表裸词豁免的研究语境不因模式误伤
        assert not _action_carries_directive("核对卖方一致预期后复核利润口径")

    def test_numeric_rebalance_never_reaches_markdown(self):
        """渲染级：「增持至4%」指令动作逐条拒绝，不出现在任何出口。"""
        manager = {
            **_MANAGER,
            "money_paths": [
                {"name": "调仓指令路径", "win_rate": "约50%",
                 "playbook": "订单落地后核对客户结构变化。",
                 "verifications": [{"action": "股东增持至4%后复核一致性", "event_ref": 0}]},
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], _dims(), [], report_id="r122", manager=manager)
        md = render_markdown(view)
        assert "增持至4%后复核一致性" not in md
        # 动作被拒后合格 playbook 保全为待定
        assert "| 待定 | 调仓指令路径（路径跟踪事项） | — | 订单落地后核对客户结构变化。 |" in md

    def test_mixed_playbook_unique_text_kept_as_pending(self):
        """mixed 反例：playbook 首条款已关联事件时不再重复为待定整句，独有条款
        （含金额数字）保留可查；数字内半角标点不拆碎。"""
        from src.schemas.deep_research_dims import EventPlan

        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(
            update={"event_calendar": [EventPlan(event="三季报披露", date="2026-10-31", plans=[])]}
        )
        playbook = "长单验收后确认收入弹性，核对 1,500.5 万元及同比增长，查对三季度审计附注所列新客户名单。"
        manager = {
            **_MANAGER,
            "money_paths": [
                {"name": "审计复核路径", "win_rate": "约40%", "playbook": playbook,
                 "verifications": [{"action": "长单验收后确认收入弹性", "event_ref": 1}]},
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], report_id="r123", manager=manager)
        md = render_markdown(view)
        # 已关联动作只保留一次（事件行，日期确定性保留），不在待定整句重复
        assert md.count("长单验收后确认收入弹性") == 1
        # 独有核验条款保留为待定，金额数字完整、不因部分重复被整条丢弃
        assert "| 待定 | 审计复核路径（路径跟踪事项） | — | 核对 1,500.5 万元及同比增长；查对三季度审计附注所列新客户名单。 |" in md

    def test_identical_playbook_not_repeated(self):
        """identical 反例：playbook 整条与已呈现动作精确相同 → 不重复输出。"""
        action = "查对三季度审计附注所列新客户名单"
        dims = _dims()
        manager = {
            **_MANAGER,
            "money_paths": [
                {"name": "审计复核路径", "win_rate": "约40%", "playbook": action,
                 "verifications": [{"action": action, "event_ref": 0}]},
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], report_id="r124", manager=manager)
        md = render_markdown(view)
        assert md.count(action) == 1  # 只在待定行一次

    def test_rule_hint_playbook_merged_into_footer(self):
        """旧 playbook 只有规则提示 → 归并到统一尾注，不输出待定行。"""
        manager = {
            **_MANAGER,
            "money_paths": [
                {"name": "观察路径", "win_rate": "约30%",
                 "playbook": "操作条件只引用规则作战计划。",
                 "verifications": [{"action": "年报披露后复核毛利率方向", "event_ref": 0}]},
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], _dims(), [], report_id="r125", manager=manager)
        md = render_markdown(view)
        assert "操作条件只引用规则作战计划" not in md  # 提示归并尾注
        assert "年报披露后复核毛利率方向" in md  # 有效动作照常待定

    def _worldview_md(self, narrative: str, reason: str) -> str:
        dims = _dims()
        dims["scenarios"] = dims["scenarios"].model_copy(
            update={"status": "degraded", "degraded_reason": reason, "narrative": narrative}
        )
        view = build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=_MANAGER)
        return render_markdown(view).split("## 三、走势")[1].split("## 四、")[0]

    def test_multi_sentence_lead_cause_deduplicated(self):
        """多句主因实证：原因含多个句号时按完整主因回剥比较，不按首段截断。"""
        from src.deep_research_dims.scenarios_dim import with_valuation_cascade

        lead = "机构目标价尚未取得：Choice查询超时，暂时无法提供估值参考。恢复数据连接后可重新生成。"
        section = self._worldview_md(lead, with_valuation_cascade(lead))
        assert section.count("机构目标价尚未取得") == 1  # narrative 与注记不再重复两遍
        assert "恢复数据连接后可重新生成" in section
        assert "主缺口及受影响章节" in section

    def test_sanitize_reason_preserves_trusted_cascade_annotation(self):
        """影响说明保全：主因按既有规则清理后，VALUATION_CASCADE 完整附回。"""
        from src.deep_research_dims.render import _sanitize_reason
        from src.deep_research_dims.scenarios_dim import with_valuation_cascade

        lead = "机构目标价尚未取得：Choice查询超时，暂时无法提供估值参考。恢复数据连接后可重新生成。"
        out = _sanitize_reason(with_valuation_cascade(lead))
        assert "恢复数据连接后可重新生成" in out
        assert "主缺口及受影响章节：缺少可追溯目标价，情景、结论与信号因此受限" in out
        # 非级联形态行为不变
        assert _sanitize_reason("Choice查询超时\nTraceback") == "Choice查询超时"
        assert _sanitize_reason("7 validation errors for X\nbody") == "数据校验未通过"


class TestThirdRoundReviewFollowups:
    """三轮审查与只读复核反例：结构化出口独立资格 / 同义动词归一 /
    报价触发执行语境 / 同源风险原文合并 / 未选信号准确限制 / 论点标题保全。"""

    def test_short_legacy_path_with_structured_verifications_kept_as_pending(self):
        """结构化核验动作独立受资格与逐条守卫，不被旧 playbook 长度门槛早退吞掉。"""

        class _ShortPathLLM:
            def call_text(self, messages, **kwargs):
                system = messages[0]["content"]
                if '"title_angle"' in system:
                    payload = {"title_angle": "应收质量复核", "section_titles": {}, "dim_verdicts": {}}
                elif '"worldview"' in system:
                    payload = {
                        "section_narratives": {},
                        "money_paths": [{
                            "name": "应收核验",
                            "playbook": "查阅财报附注",
                            "verifications": [
                                {"action": "取得三季报原文并核对应收账款账龄", "event_ref": 0},
                            ],
                        }],
                    }
                else:
                    payload = {"section_narratives": {}}
                return type("R", (), {"content": json.dumps(payload, ensure_ascii=False)})()

        dims = _dims()
        manager = generate_manager_writeup(_ShortPathLLM(), "协创数据", "300857", dims, [])
        assert manager["money_paths"], "短旧段落+有效结构化核验不被早退吞掉"
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], manager=manager)
        md = render_markdown(view)
        assert "| 待定 | 应收核验（路径跟踪事项） | — | 取得三季报原文并核对应收账款账龄 |" in md

    def test_synonym_verify_verb_merges_within_same_event(self):
        """同事件内仅核验动词不同（核验/复核）按词面保守归一合并，独有证据保留；
        动词表外复合句式（对照…）不归一。"""
        from src.schemas.deep_research_dims import EventPlan

        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(
            update={"event_calendar": [
                EventPlan(
                    event="年报披露", date="2027-04-30", outcomes=[],
                    plans=["核验年报毛利率方向", "对照公告核验交付进度"],
                ),
            ]}
        )
        manager = {
            **_MANAGER,
            "money_paths": [
                {"name": "年报复核", "win_rate": "约40%",
                 "playbook": "年报口径复核增长方向。",
                 "verifications": [
                     {"action": "复核年报毛利率方向", "event_ref": 1},
                     {"action": "查对新客户名单披露", "event_ref": 1},
                 ]},
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], report_id="r126", manager=manager)
        md = render_markdown(view)
        assert md.count("核验年报毛利率方向") == 1  # 已有预案保留一次
        assert md.count("复核年报毛利率方向") == 0  # 同义同事件动作归并
        assert "查对新客户名单披露" in md  # 独有证据保留
        assert md.count("对照公告核验交付进度") == 1  # 复合句式预案原样保留

    def test_quote_triggered_exit_rejected_research_context_allowed(self):
        """报价触发+退出执行的组合语境拒绝；裸词研究语境保留（不扩大裸词拒绝）。"""
        from src.deep_research_dims.manager_writeup import _action_carries_directive

        assert _action_carries_directive("跌破20元立即退出")
        assert not _action_carries_directive("核验基金退出主要股东名单")
        assert not _action_carries_directive("核验毛利率是否跌破披露阈值")
        manager = {
            **_MANAGER,
            "money_paths": [
                {"name": "执行语境路径", "win_rate": "约40%",
                 "playbook": "订单披露后核对客户结构变化。",
                 "verifications": [{"action": "跌破20元立即退出", "event_ref": 0}]},
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], _dims(), [], report_id="r127", manager=manager)
        md = render_markdown(view)
        assert "跌破20元立即退出" not in md
        assert "| 待定 | 执行语境路径（路径跟踪事项） | — | 订单披露后核对客户结构变化。 |" in md

    def test_intel_alert_repeat_merged_via_original_risk_entries(self):
        """走势回退与消息面同源风险原文只在消息面保留一份；含内部分号的原始
        条目整条去除不拆碎，独有风险措辞与催化保留，风险节指引保留。"""
        from src.schemas.report_schema import Intelligence
        from src.schemas.value_scenarios import ValueScenarios

        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(
            update={"intelligence": Intelligence(risk_alerts=["客户集中度继续上升；采购可能转移"])}
        )
        dims["scenarios"] = dims["scenarios"].model_copy(
            update={
                "status": "ok",
                "valuation_basis": "none",
                "scenarios": ValueScenarios(risks=[
                    "客户集中度继续上升；采购可能转移",
                    "独立风险措辞：原料价格上行",
                ]),
                "narrative": (
                    "未取得可追溯目标价，本报告采用非估值分析。 后续观察/催化：客户新签订单落地。"
                    " 主要风险/反证：客户集中度继续上升；采购可能转移；独立风险措辞：原料价格上行。"
                ),
            }
        )
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], manager=_MANAGER)
        md = render_markdown(view)
        assert md.count("客户集中度继续上升；采购可能转移") == 1  # 消息面原文一份
        worldview = md.split("## 三、走势")[1].split("## 四、")[0]
        assert "客户集中度继续上升" not in worldview
        assert "独立风险措辞：原料价格上行" in worldview  # 独有风险措辞保留
        assert "客户新签订单落地" in worldview  # 场景独有催化保留
        risk_section = md.split("## 四、风险矩阵")[1].split("## 五、评分表")[0]
        assert "消息面详析" in risk_section  # 风险节指引保留

    def test_pending_footer_note_driven_by_merge_fact(self):
        """表尾「来自赚钱路径」说明由合并事实判定：日历原生待定日期不触发。"""
        from src.schemas.deep_research_dims import EventPlan

        dims = _dims()
        dims["intel"] = dims["intel"].model_copy(
            update={"event_calendar": [EventPlan(event="等待年报披露", date="", outcomes=[], plans=[])]}
        )
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], dims, [], manager=_MANAGER)
        md = render_markdown(view)
        assert "| 日期待定 | 等待年报披露 |" in md
        assert "来自对应赚钱路径" not in md

    def test_signal_skipped_states_actual_scope(self):
        """仅主动未选信号：首屏按实际状态生成简明限制，不误报依据不完整；
        首屏与附录不把占位评级/置信度当作实际结果。"""
        dims = _dims()
        dims["signal"] = DIM_MODELS["signal"](status="skipped")
        view = build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=_MANAGER)
        md = render_markdown(view)
        front = md.split("## 一、结论")[0]
        assert "本次未选择生成信号维度" in front
        assert "财务估值或资金依据不完整" not in md
        assert "置信度：" not in front
        assert "置信度：中" not in front
        assert "信号：本次未选择生成信号维度" in md
        assert "信号：中性" not in md

    def test_body_leading_front_sentence_stripped_keeps_unique_tail(self):
        """正文完整重复首句（首句自带句读结尾）时确定性剥离，保留独有后句；
        论点独有标题保留、重复正文只去重复部分。"""
        dims = _dims()
        one = "现金流由营运改善驱动。"
        dims["signal"] = dims["signal"].model_copy(update={"one_sentence": one})
        manager = {
            "section_narratives": {"investment": one + "独有后句补充：渠道库存去化。"},
            "thesis_points": [
                {"header": "独有论点", "body": "独有正文：订单结构变化。"},
                {"header": "原文确认尚未完成", "body": one},
            ],
        }
        view = build_view("样本", "300260", "2026-11-20", [], dims, [], manager=manager)
        md = render_markdown(view)
        conclusion = md.split("## 一、结论")[1].split("## 二、盘面")[0]
        assert md.count(one) == 1  # 首屏唯一出口
        assert "独有后句补充：渠道库存去化。" in conclusion
        assert ("现金流由营运改善驱动。独有后句补充") not in conclusion  # 完整重复句已剥
        # 独有标题保留，重复 body 只去掉重复的那部分；只有标题的最后一条与
        # 规则表标题之间保留段落空行（不被 Markdown 合并进同一段）
        assert "■ **原文确认尚未完成。**" in conclusion
        assert conclusion.count(one) == 0
        assert "■ **独有论点。** 独有正文：订单结构变化。" in conclusion
        assert "**核心论点**：" in conclusion
        assert "■ **原文确认尚未完成。**\n\n**规则作战计划**" in md

    def test_body_prefix_without_sentence_boundary_not_stripped(self):
        """首句无句读分界（「需求改善」vs「需求改善有限」含义可能不同）不剥离。"""
        dims = _dims()
        prefix = "需求改善"
        dims["signal"] = dims["signal"].model_copy(update={"one_sentence": prefix})
        manager = {
            "section_narratives": {"investment": prefix + "有限是独有判断，后续句补充观察条件说明。"},
        }
        view = build_view("样本", "300260", "2026-11-20", [], dims, [], manager=manager)
        md = render_markdown(view)
        conclusion = md.split("## 一、结论")[1].split("## 二、盘面")[0]
        assert "需求改善有限是独有判断" in conclusion  # 原文保全，不误剥

    def test_scoring_version_only_in_score_table(self):
        """评分版本只在第五节评分表一处（首屏引言与附录运行元信息不再重复）。"""
        dims = _dims()
        dims["six_dim"] = dims["six_dim"].model_copy(update={"scoring_version": "v9.9-fixture"})
        md = render_markdown(build_view("样本", "300260", "2026-11-20", [], dims, [], manager=_MANAGER))
        assert md.count("v9.9-fixture") == 1
        score_section = md.split("## 五、评分表")[1].split("## 六、分项依据")[0]
        assert "v9.9-fixture" in score_section
        assert "1. 结论：投资判断" in md


class TestRealPlanRuleEntry116:
    """工单 6 真实入口：规则产出单位的文本聚合承载独有约束；严格补仓边界。"""

    def _real_plan(self, price, support, ma20=None, amplitude=None):
        from src.deep_research_dims.context import SharedContext
        from src.deep_research_dims.plan_dim import build_plan_dim

        ctx = SharedContext("fixture", "fixture", "2026-10-23")
        ctx.quote = {"price": price}
        high = price + (amplitude if amplitude is not None else price * 0.01)
        low = price - (amplitude if amplitude is not None else price * 0.01)
        ctx.history = [{"high": high, "low": low, "close": price} for _ in range(15)]
        position = {"current_price": price, "support_level": support}
        if ma20 is not None:
            position["ma20"] = ma20
        return build_plan_dim(ctx, {"perspective": {"price_position": position}}, "观察")

    def test_real_rule_entry_aggregates_unique_constraints(self):
        """真实正常规则入口：清单独有约束聚合进风控文本，经渲染一处可读。"""
        plan = self._real_plan(100.0, 95.0, ma20=94.0)
        assert plan.sniper_points is not None
        risk = plan.position_strategy.risk_control or ""
        assert "不补仓" in risk
        assert "分批止盈至少一半" in risk
        assert "出现报告外重大公告，暂停执行并重检" in risk
        assert "量比 ≥ 1.5" in (plan.position_strategy.entry_plan or "")  # 量比说明保留
        dims = _dims()
        dims["plan"] = plan
        md = render_markdown(build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=_MANAGER))
        assert "分批止盈至少一半" in md
        assert "出现报告外重大公告，暂停执行并重检" in md
        assert "不补仓" in md

    def test_atr_eight_bp_equal_entry_and_secondary_stays_valid(self):
        """ATR=0.008、现价=支撑=10 → 首批=补仓=10.0 不构成违规（本 PR 基线行为：
        补仓不高于首批即可，与 builder 成文共享判定 plan_has_valid_points 同一
        谓词），规则表出点位行、事件表尾注指向规则计划而非观察分支。"""
        from src.schemas.deep_research_dims import EventPlan

        plan = self._real_plan(10.0, 10.0, amplitude=0.004)
        sniper = plan.sniper_points
        assert sniper is not None
        assert float(sniper.ideal_buy) == float(sniper.secondary_buy) == 10.0
        dims = _dims()
        dims["plan"] = plan
        dims["intel"] = dims["intel"].model_copy(
            update={"event_calendar": [EventPlan(event="年报披露", date="2027-04-30")]}
        )
        md = render_markdown(build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=_MANAGER))
        assert "| T1-L |" in md
        assert "仅有观察条件" not in md  # 事件表尾注有有效点位分支

    @pytest.mark.parametrize("support", [95.0, 0.0])  # 有效点位方案 / 无点位观察方案
    @pytest.mark.parametrize("outlet", ["playbook", "verifications", "final"])
    def test_rule_builder_text_stays_in_rule_paths(self, outlet, support):
        """复审（五、六轮）：真实 builder 的规则文本被旧稿、结构化核验或终读复述时，只保留
        同处的独立核验；规则表照常显示。执行清单按结构化动作槽的同一边界区分：带明确
        交易语义的条目属于规则表出口，其余（无点位方案的「复核数据源支撑位口径…」）
        是规则表不显示的研究核验，引用后保留。断言直接取 builder 产出。"""
        from datetime import date

        from src.deep_research_dims import phase_dim
        from src.deep_research_dims.context import SharedContext
        from src.deep_research_dims.manager_writeup import _action_carries_directive

        plan = self._real_plan(100.0, support, ma20=94.0)
        with (
            patch.object(phase_dim, "is_market_open", return_value=True),
            patch.object(phase_dim, "infer_market_phase", return_value=phase_dim.MarketPhase.POSTMARKET),
            patch.object(phase_dim, "get_effective_trading_date", return_value=date(2026, 11, 20)),
        ):
            phase = phase_dim.build_phase_dim(SharedContext("fixture", "fixture", "2026-11-20"))
        strategy, sniper = plan.position_strategy, plan.sniper_points
        trade = [item for item in plan.action_checklist if _action_carries_directive(item)]
        shown = f"{strategy.entry_plan}{strategy.risk_control}"  # 规则表实际展示的规则文本
        research = [item for item in plan.action_checklist if not _action_carries_directive(item) and item not in shown]
        assert trade
        phrases = (
            *trade, strategy.entry_plan, strategy.risk_control,
            phase.phase.immediate_action, *phase.phase.watch_conditions,
        )
        dims = _dims()
        dims["plan"], dims["phase"] = plan, phase

        def render(raw):
            if outlet == "final":
                return render_markdown(build_view(
                    "fixture", "300260", "2026-10-13", [], dims, [], final_conclusion=raw,
                ))
            key = "playbook" if outlet == "playbook" else "verifications"
            path = {"name": "季报核验", key: raw if key == "playbook" else [{"action": raw}]}
            return render_markdown(build_view(
                "fixture", "300260", "2026-10-13", [], dims, [], manager={**_MANAGER, "money_paths": [path]},
            ))

        def sections(md):
            return (
                md.split("## 一、结论")[1].split("**规则作战计划**")[0],
                md.split("## 三、走势")[1].split("## 四、")[0],
            )

        for phrase in phrases:
            md = render(f"核验季报；{phrase}。")
            conclusion, event = sections(md)
            assert "核验季报" in (conclusion if outlet == "final" else event), (outlet, phrase)
            for section in (conclusion, event):
                for part in phrase.replace("；", "，").split("，"):
                    assert not part.strip() or part.strip() not in section, (outlet, phrase, part)
        for note in research:
            conclusion, event = sections(render(f"核验季报；{note}。"))
            assert note in (conclusion if outlet == "final" else event), (outlet, note)
        # 规则表照常显示：有效点位方案显示规则点位与规则原文，观察方案显示观察条件
        if sniper is not None:
            assert f"| T1-L | 空仓/未入场 | 首批入场 | {sniper.ideal_buy} |" in md
            assert strategy.entry_plan in md and strategy.risk_control in md
        else:
            assert "| 观察条件（未形成可执行点位） |" in md

    def test_rule_builder_equivalent_wording_and_trailing_fact(self):
        """复审（六轮补充）：权威规则文本容忍等价格式（数值旁的单位与句读、≥ 的文字写法），
        规则区间之后由并列连词引出的独有事实保留；分隔空格后的核验前导仍引出持有指令。"""
        from datetime import date

        from src.deep_research_dims import phase_dim
        from src.deep_research_dims.context import SharedContext

        plan = self._real_plan(100.0, 95.0, ma20=94.0)
        with (
            patch.object(phase_dim, "is_market_open", return_value=True),
            patch.object(phase_dim, "infer_market_phase", return_value=phase_dim.MarketPhase.POSTMARKET),
            patch.object(phase_dim, "get_effective_trading_date", return_value=date(2026, 11, 20)),
        ):
            phase = phase_dim.build_phase_dim(SharedContext("fixture", "fixture", "2026-11-20"))
        dims = _dims()
        dims["plan"], dims["phase"] = plan, phase
        sniper, ideal = plan.sniper_points, plan.action_checklist[0]
        cases = (
            (f"核验订单；到达 {sniper.take_profit}元，分批止盈至少一半。", "分批止盈至少一半", ("核验订单",)),
            (f"核验订单；{ideal.replace('至 96.0', '至96.0').replace('≥', '达到')}。", "执行首批买入", ("核验订单",)),
            (f"到达 {sniper.take_profit} 分批止盈至少一半以及北美订单尚未验收。", "分批止盈至少一半", ("北美订单尚未验收",)),
            (f"到达 {sniper.take_profit} 分批止盈至少一半（北美订单尚未验收）。", "分批止盈至少一半", ("北美订单尚未验收",)),
            (f"到达 {sniper.take_profit} 分批止盈至少一半（北美订单尚未验收）。", "分批止盈至少一半", ("北美订单尚未验收",)),
            (f"核验订单；到达 {int(sniper.take_profit)} 元后分批止盈至少一半；北美订单尚未验收。",
             "分批止盈至少一半", ("核验订单", "北美订单尚未验收")),
            ("关税仍未落地， 核验订单后持有至年报。", "持有至年报", ("关税仍未落地",)),
        )
        for raw, banned, evidences in cases:
            # 同一文本同时走终读与旧 playbook 两个出口
            md = render_markdown(build_view(
                "fixture", "300260", "2026-10-13", [], dims, [], final_conclusion=raw,
                manager={**_MANAGER, "money_paths": [{"name": "季报核验", "playbook": raw}]},
            ))
            for section in (
                md.split("## 一、结论")[1].split("**规则作战计划**")[0],
                md.split("## 三、走势")[1].split("## 四、")[0],
            ):
                assert banned not in section, raw
                for evidence in evidences:
                    assert section.count(evidence) == 1, (raw, evidence)


def test_qualified_writeup_keeps_old_signature_on_rule_boundary():
    """资格入口单独调用（不传权威规则文本）保持旧签名可用：在入口内求出当前规则文本，
    旧 playbook 仍从同一执行区间边界净化。"""
    from src.deep_research_dims.manager_writeup import qualified_manager_writeup

    plan = TestRealPlanRuleEntry116()._real_plan(100.0, 95.0, ma20=94.0)
    dims = _dims()
    dims["plan"] = plan
    manager = {**_MANAGER, "money_paths": [{"name": "季报核验", "playbook": f"核验季报；{plan.action_checklist[0]}。"}]}
    paths = qualified_manager_writeup(manager, dims)["money_paths"]
    assert [(path["name"], path["playbook"]) for path in paths] == [("季报核验", "核验季报。")]


def test_nonvaluation_prompts_carry_fixed_conclusion_expression():
    """固定结论表述是提示词与终读声明识别的同一真源：非估值各波次提示词都含该表述。"""
    from src.deep_research_dims.manager_writeup import OBSERVATION_CONCLUSION

    dims = _dims()
    dims["scenarios"] = dims["scenarios"].model_copy(
        update={"status": "ok", "valuation_basis": "none", "target_price": None}
    )
    prompts: list[str] = []

    def wave(adapter, system, facts, **kwargs):
        prompts.append(system)
        return {}

    with patch("src.deep_research_dims.manager_writeup._call_wave", side_effect=wave):
        generate_manager_writeup(object(), "fixture", "300260", dims, [])
    assert prompts and all(OBSERVATION_CONCLUSION in system for system in prompts)


class TestMergedPlanRuleTable116:
    """issue #116：技术点位表与按持仓状态操作表合并为一张规则作战计划表。

    四种语义：完备方案 / 完整仅观察 / 部分报告独立点位 / degraded、skipped
    残留载荷不渲染（状态先行，复用 plan_has_valid_points 同一谓词）。
    """

    def _plan_dims(self):
        """现价 + 完备规则计划（有效点位 + 入场/仓位/风控原文）。"""
        from src.schemas.report_schema import (
            DataPerspective,
            PositionStrategy,
            PricePosition,
            SniperPoints,
        )

        dims = _dims()
        dims["data"] = dims["data"].model_copy(
            update={"perspective": DataPerspective(price_position=PricePosition(current_price=31.92))}
        )
        dims["plan"] = dims["plan"].model_copy(
            update={
                "sniper_points": SniperPoints(
                    ideal_buy=27.5, secondary_buy=26.5, stop_loss=24.0, take_profit=33.0,
                ),
                "position_strategy": PositionStrategy(
                    suggested_position="2成试仓",
                    entry_plan=(
                        "条件买入（未持仓视角）：回落至 27.5 且当日量比 ≥ 1.5 触发首批，"
                        "26.5 补第二批；触发前以观察为主，非按现价追高"
                    ),
                    risk_control=(
                        "首批成交后，跌破 24.0 无条件止损（相对首批入场锚计算）；"
                        "单笔亏损控制在账户 1% 内；本计划未取得用户持仓成本，"
                        "已有持仓请按自身成本另行评估"
                    ),
                ),
            }
        )
        return dims

    def _conclusion_md(self, dims, manager=_MANAGER) -> tuple[str, str]:
        view = build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=manager)
        md = render_markdown(view)
        return md, md.split("## 一、结论")[1].split("## 二、盘面")[0]

    def test_complete_plan_single_table_with_points_and_states(self):
        """完备方案：一张表承载编号点位、适用状态、入场/仓位/风控，两表合一；
        台账编号说明与买卖脚注仅在有效点位方案展示（对照 degraded 隐藏）。"""
        dims = self._plan_dims()
        md, conclusion = self._conclusion_md(dims)
        # 点位行带台账编号与适用状态，各点位与规则输出一致（补仓以首批成交为前提）
        assert "| T1-L | 空仓/未入场 | 首批入场 | 27.5 |" in conclusion
        assert "| T1-R | 首批成交后 | 补仓 | 26.5 |" in conclusion
        assert "| T1-SL | 已持仓（参考） | 止损 | 24.0 |" in conclusion
        assert "| T1-S1 | 已持仓（参考） | 止盈 | 33.0 |" in conclusion
        # 综合评级与技术参考分开标注
        assert "综合评级（非技术参考）" in conclusion
        # 独有内容保留：量比条件、仓位、风险约束（止损锚点/持仓成本未知）
        assert "量比 ≥ 1.5" in conclusion
        assert "2成试仓" in conclusion
        assert "已有持仓请按自身成本另行评估" in conclusion
        # 台账编号说明与怎么读脚注（有效点位方案专属，原 #115 反例 3 对照）
        assert "台账编号" in conclusion
        assert "📌 怎么读这张表" in md
        # 旧两张表形态消失，同值与条件不再重复
        assert "**按持仓状态的操作决策**" not in md
        assert "独立技术点位与模拟记录" not in md
        assert "27.5 / 26.5" not in md and "24 / 33" not in md
        assert "**规则作战计划**" in conclusion

    def test_watch_only_plan_shows_conditions_without_points(self):
        """完整仅观察（plan ok 无有效点位）：只显示观察条件，不显示点位行。"""
        from src.schemas.report_schema import PositionStrategy

        dims = self._plan_dims()
        dims["plan"] = dims["plan"].model_copy(
            update={
                "sniper_points": None,
                "position_strategy": PositionStrategy(
                    suggested_position="观察",
                    entry_plan=(
                        "当前价格结构未形成可执行买入方案（止损 24.0 不低于补仓价 26.5）；"
                        "保留观察，触发条件：回落站稳支撑 28.0 且量比放大"
                    ),
                    risk_control="无有效止损锚，不生成买卖指令；待形成一致价格关系后重估",
                ),
            }
        )
        md, conclusion = self._conclusion_md(dims)
        # 观察条件保留规则原文
        assert "回落站稳支撑 28.0 且量比放大" in conclusion
        assert "无有效止损锚" in conclusion
        # 无任何可操作点位行
        assert "| T1-L |" not in conclusion
        assert "| T1-R |" not in conclusion
        assert "| T1-SL |" not in conclusion
        assert "| T1-S1 |" not in conclusion
        # issue #116 终检：观察表只承载观察情况，无 T1-0 建仓语义与现价行
        # （评级/现价已在首屏；合格建仓结论与「未形成可执行方案」不再同表矛盾）
        assert "综合评级（非技术参考）" not in conclusion
        assert "| — | — | 现价 |" not in conclusion
        assert "27.5 / 26.5" not in md

    def test_real_watch_plan_with_qualified_conclusion_has_no_t10_conflict(self):
        """终检反例：真实 build_plan_dim（支撑脏值 → status=ok 观察计划）配合格
        建仓结论——表内不再并排「建仓（建议开始分批买入）」与「不形成可执行
        买入方案」的矛盾语义，只显示观察条件；评级与现价以首屏为准。"""
        from src.deep_research_dims.context import SharedContext
        from src.deep_research_dims.plan_dim import build_plan_dim
        from src.schemas.investment_conclusion import InvestmentConclusion

        ctx = SharedContext("fixture", "fixture", "2026-10-23")
        ctx.quote = {"price": 31.92}
        ctx.history = [
            {"high": 32.24, "low": 31.60, "close": 31.92} for _ in range(15)
        ]
        plan = build_plan_dim(
            ctx,
            {"perspective": {"price_position": {"current_price": 31.92, "support_level": 0}}},
            "观察",
        )
        assert plan.status == "ok" and plan.sniper_points is None
        assert "支撑位数据无效" in (plan.position_strategy.entry_plan or "")
        dims = self._plan_dims()
        dims["plan"] = plan
        dims["conclusion"] = dims["conclusion"].model_copy(
            update={"conclusion": InvestmentConclusion(action="建仓")}
        )
        _, conclusion = self._conclusion_md(dims)
        assert "建仓（建议开始分批买入）" not in conclusion
        assert "综合评级（非技术参考）" not in conclusion
        assert "| — | — | 现价 |" not in conclusion
        # 观察条件保留规则原文（重拼固定形态），仓位固定「观察」
        assert "支撑位数据无效，本次不形成可执行买入方案；保留观察，待支撑数据修复后重估" in conclusion
        assert "| — | 所有状态 | 仓位建议 | 观察 |" in conclusion

    def test_partial_report_keeps_independent_points_and_flags_rating(self):
        """部分报告 + 独立有效技术点位：点位仍可读，综合评级标注依据不足。"""
        dims = self._plan_dims()
        for key in ("fundamental", "capital", "scenarios", "conclusion", "signal"):
            dims[key] = dims[key].model_copy(
                update={"status": "degraded", "degraded_reason": "研究未完成"}
            )
        _, conclusion = self._conclusion_md(dims, manager={})
        # 独立技术参考仍可读（点位、状态、量比条件、仓位风控保留）
        assert "| T1-L | 空仓/未入场 | 首批入场 | 27.5 |" in conclusion
        assert "| T1-SL | 已持仓（参考） | 止损 | 24.0 |" in conclusion
        assert "量比 ≥ 1.5" in conclusion
        assert "已有持仓请按自身成本另行评估" in conclusion
        # 综合评级如实标注依据不足
        assert "综合评级（非技术参考）" in conclusion
        assert "综合评级不可用" in conclusion

    def test_degraded_plan_residual_payload_not_rendered(self):
        """关键反例（合并 #115 反例 3 与台账/脚注隐藏回归）：degraded 计划挂残留
        点位/入场/风控/仓位 → 只显示状态说明；事件表尾注同判、无台账编号与
        买卖脚注、无点位行。"""
        from src.schemas.deep_research_dims import EventPlan

        dims = self._plan_dims()
        dims["plan"] = dims["plan"].model_copy(
            update={"status": "degraded", "degraded_reason": "日线不足 15 条，无法计算 ATR"}
        )
        dims["intel"] = dims["intel"].model_copy(
            update={"event_calendar": [EventPlan(event="年报披露", date="2027-04-30")]}
        )
        md, conclusion = self._conclusion_md(dims)
        # 残留点位、入场/风控命令及仓位一律不出现
        assert "27.5" not in conclusion and "26.5" not in conclusion
        assert "24.0" not in conclusion
        assert "33.0" not in conclusion
        assert "量比 ≥ 1.5" not in conclusion
        assert "2成试仓" not in conclusion
        assert "已有持仓请按自身成本另行评估" not in conclusion
        assert "| T1-L |" not in conclusion
        assert "| 空仓/未入场 | 首批入场 | 27.5 |" not in md
        # 只显示对应状态和允许的观察条件
        assert "规则计划未完整完成" in conclusion
        assert "日线不足 15 条，无法计算 ATR" in conclusion
        assert "本次不提供操作点位" in conclusion
        # issue #116 终检：degraded 表只留状态说明，无 T1-0 与现价行（首屏已承载）
        assert "综合评级（非技术参考）" not in conclusion
        assert "| — | — | 现价 |" not in conclusion
        # 事件表尾注按实际状态说明（不为 degraded 计划指向有效点位计划）
        assert "操作条件以报告规则作战计划为准" not in md
        # 无台账编号说明与买卖脚注
        assert "台账编号" not in conclusion
        assert "📌 怎么读这张表" not in md

    def test_skipped_plan_shows_status_not_residual(self):
        """关键反例：skipped 计划挂残留载荷 → 只显示未选状态说明。"""
        dims = self._plan_dims()
        dims["plan"] = dims["plan"].model_copy(update={"status": "skipped"})
        _, conclusion = self._conclusion_md(dims)
        assert "27.5" not in conclusion
        assert "量比 ≥ 1.5" not in conclusion
        assert "2成试仓" not in conclusion
        assert "未选择生成规则计划" in conclusion
        assert "本次不提供操作点位" in conclusion
        # issue #116 终检：skipped 表只留状态说明，无 T1-0 与现价行
        assert "综合评级（非技术参考）" not in conclusion
        assert "| — | — | 现价 |" not in conclusion

    def test_watch_only_dirty_instruction_payload_never_shown(self):
        """审查反例 1：ok 无点位挂「立即买入123.45」类残留 → 观察区只展示安全观察条件。"""
        from src.schemas.report_schema import PositionStrategy

        dims = self._plan_dims()
        dims["plan"] = dims["plan"].model_copy(
            update={
                "sniper_points": None,
                "position_strategy": PositionStrategy(
                    suggested_position="2成入场",
                    entry_plan="立即买入123.45，跌破654.32立即止损",
                    risk_control="跌破654.32立即止损",
                ),
            }
        )
        _, conclusion = self._conclusion_md(dims)
        assert "123.45" not in conclusion
        assert "654.32" not in conclusion
        assert "2成入场" not in conclusion
        assert "立即买入" not in conclusion
        assert "未形成可执行点位方案，保留观察" in conclusion
        assert "| — | 所有状态 | 仓位建议 | 观察 |" in conclusion

    def test_watch_entry_tail_appended_instruction_not_passed_through(self):
        """二轮审查：指令追加在正常观察句尾部 → 长句整体不透传，重拼固定文案。"""
        from src.schemas.report_schema import PositionStrategy

        dims = self._plan_dims()
        dims["plan"] = dims["plan"].model_copy(
            update={
                "sniper_points": None,
                "position_strategy": PositionStrategy(
                    suggested_position="观察",
                    entry_plan=(
                        "当前价格结构未形成可执行买入方案（首批入场价 27.5 低于补仓价 36.0）；"
                        "保留观察，触发条件：回落站稳支撑 28.0 且量比放大，立即买入123.45"
                    ),
                    risk_control="无有效止损锚，不生成买卖指令；待形成一致价格关系后重估",
                ),
            }
        )
        _, conclusion = self._conclusion_md(dims)
        assert "立即买入" not in conclusion and "123.45" not in conclusion
        # 尾部锚定失败 → 整句不透传（含原观察锚），回退安全观察句
        assert "回落站稳支撑" not in conclusion
        assert "未形成可执行点位方案，保留观察" in conclusion

    def test_watch_entry_paren_injected_instruction_not_passed_through(self):
        """二轮审查：指令插进「支撑位数据无效（…）」括号 → 只重拼固定文案，不透传括号内容。"""
        from src.schemas.report_schema import PositionStrategy

        dims = self._plan_dims()
        dims["plan"] = dims["plan"].model_copy(
            update={
                "sniper_points": None,
                "position_strategy": PositionStrategy(
                    suggested_position="观察",
                    entry_plan=(
                        "支撑位数据无效（立即买入123.45），"
                        "本次不形成可执行买入方案；保留观察，待支撑数据修复后重估"
                    ),
                    risk_control="支撑数据无效时无有效方案锚，不生成买卖指令",
                ),
            }
        )
        _, conclusion = self._conclusion_md(dims)
        assert "立即买入" not in conclusion and "123.45" not in conclusion
        # 形态识别只用于选择固定文案，括号内容（脏值原文）不透传
        assert "支撑位数据无效，本次不形成可执行买入方案；保留观察，待支撑数据修复后重估" in conclusion

    def test_watch_entry_valid_shape_rebuilt_with_extracted_anchor(self):
        """正常 builder 观察句（合法锚）→ 严格抽取尾部数值重拼固定文案，violation 不透传。"""
        from src.schemas.report_schema import PositionStrategy

        dims = self._plan_dims()
        dims["plan"] = dims["plan"].model_copy(
            update={
                "sniper_points": None,
                "position_strategy": PositionStrategy(
                    suggested_position="观察",
                    entry_plan=(
                        "当前价格结构未形成可执行买入方案（首批入场价 27.5 低于补仓价 36.0）；"
                        "保留观察，触发条件：回落站稳支撑 28.5 且量比放大"
                    ),
                    risk_control="无有效止损锚，不生成买卖指令；待形成一致价格关系后重估",
                ),
            }
        )
        _, conclusion = self._conclusion_md(dims)
        # 锚数值来自严格匹配抽取，固定文案重拼
        assert "回落站稳支撑 28.5 且量比放大" in conclusion
        # 括号内 violation 原文不透传（看似规则的长句不整句放行）
        assert "首批入场价 27.5 低于补仓价 36.0" not in conclusion
        assert "36.0" not in conclusion

    def test_watch_with_live_phase_conditions_keeps_readonly_notes_only(self):
        """审查补充：正常阶段载荷（watch_conditions 含执行文案）+ 无有效计划
        → 表内不借阶段执行文案，只保留 builder 只读观察说明与状态。"""
        from src.schemas.report_schema import PhaseDecision, PositionStrategy

        dims = self._plan_dims()
        dims["phase"] = dims["phase"].model_copy(
            update={"phase": PhaseDecision(watch_conditions=[
                "触发价到达且量能配合（量比 ≥ 1.5）",
                "跌破止损位无条件执行",
            ])}
        )
        dims["plan"] = dims["plan"].model_copy(
            update={
                "sniper_points": None,
                "position_strategy": PositionStrategy(
                    suggested_position="观察",
                    entry_plan=(
                        "当前价格结构未形成可执行买入方案（首批入场价 27.5 低于补仓价 36.0）；"
                        "保留观察，触发条件：回落站稳支撑 28.0 且量比放大"
                    ),
                    risk_control=None,
                ),
            }
        )
        _, conclusion = self._conclusion_md(dims)
        # builder 只读观察说明保留
        assert "回落站稳支撑 28.0 且量比放大" in conclusion
        # 阶段执行文案不进表（watch_conditions 整列表不借，风控无合法内容时为 N/A）
        assert "触发价到达且量能配合" not in conclusion
        assert "跌破止损位无条件执行" not in conclusion

    def test_relation_violation_points_fall_back_to_watch(self):
        """审查反例 2：补仓价高于首批（顺序颠倒）不构成有效方案，合表与事件
        尾注同判定走观察。"""
        from src.schemas.deep_research_dims import EventPlan
        from src.schemas.report_schema import SniperPoints

        dims = self._plan_dims()
        dims["plan"] = dims["plan"].model_copy(
            update={"sniper_points": SniperPoints(ideal_buy=27.5, secondary_buy=36.0, stop_loss=24.0, take_profit=33.0)}
        )
        dims["intel"] = dims["intel"].model_copy(
            update={"event_calendar": [EventPlan(event="年报披露", date="2027-04-30")]}
        )
        md, conclusion = self._conclusion_md(dims)
        assert "| T1-L |" not in conclusion
        assert "| T1-R |" not in conclusion
        assert "未形成可执行点位方案，保留观察" in conclusion
        # 事件表尾注同一谓词：观察分支文案
        assert "仅有观察条件" in md
        # 无有效方案不展示台账编号说明与买卖脚注（审查反例 3 同段验证）
        assert "台账编号" not in conclusion
        assert "📌 怎么读这张表" not in md

    def test_nonfinite_points_rejected_by_shared_predicate(self):
        """审查反例 2：非有限点位不构成有效方案（共享谓词单元级）。"""
        from src.deep_research_dims.manager_writeup import plan_has_valid_points
        from src.schemas.deep_research_dims import PlanDim
        from src.schemas.report_schema import SniperPoints

        good = PlanDim(status="ok", sniper_points=SniperPoints(
            ideal_buy=27.5, secondary_buy=26.5, stop_loss=24.0, take_profit=33.0))
        assert plan_has_valid_points(good)
        assert not plan_has_valid_points(PlanDim(status="ok", sniper_points=SniperPoints(
            ideal_buy=27.5, secondary_buy=26.5, stop_loss=24.0, take_profit=float("inf"))))
        assert not plan_has_valid_points(PlanDim(status="ok", sniper_points=SniperPoints(
            ideal_buy=27.5, secondary_buy=26.5, stop_loss=24.0, take_profit=float("nan"))))


class TestPostReviewSettlement113:
    """深度投研 #113–#117 复审终检：论点同名异正文、报价触发守卫紧邻边界、
    真实缺项评分声明与回放说明各一处、降级信号真实原因不冒充占位信号。"""

    def test_same_header_unique_bodies_both_render_true_duplicate_dropped(self):
        """#114 复审：同名「需求改善」的两条独立正文都渲染（第二条独有审计附注
        保留）；标题与正文均与已见条目相同时才整条去重；正文重复的条目保留
        独有标题。按实际渲染核查。"""
        manager = {
            **_MANAGER,
            "thesis_points": [
                {"header": "需求改善", "body": "订单能见度到二季度，出货节奏前低后高。"},
                {"header": "需求改善", "body": "应收周转 164 天是独有审计附注，回款质量是关键约束。"},
                {"header": "需求改善", "body": "订单能见度到二季度，出货节奏前低后高。"},
                {"header": "回款约束（独有标题）", "body": "应收周转 164 天是独有审计附注，回款质量是关键约束。"},
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], _dims(), [], report_id="r130", manager=manager)
        md = render_markdown(view)
        # 同名异正文：两条正文都保留
        assert "订单能见度到二季度，出货节奏前低后高。" in md
        assert "应收周转 164 天是独有审计附注，回款质量是关键约束。" in md
        assert md.count("■ **需求改善。**") == 2
        # 同标题 + 同正文（整条复述）→ 整条去重，不再多渲染一条同名条目
        assert md.count("订单能见度到二季度，出货节奏前低后高。") == 1
        # 同正文异标题：独有标题保留，重复正文只去重复部分
        assert "■ **回款约束（独有标题）。**" in md
        assert md.count("应收周转 164 天是独有审计附注，回款质量是关键约束。") == 1

    def test_quote_trigger_adjacent_execution_rejected_cross_subject_verification_kept(self):
        """#115 复审：守卫只吃报价触发后紧接的执行动作（条件/执行连接词与标点
        的有限组合可重复，如「后立即」「，立即」「就」），不跨主体吞入「核验
        股价跌破20元后基金是否退出前十大股东」类合法核验；已知执行反例与
        T1/数字调仓语义不变。"""
        from src.deep_research_dims.manager_writeup import _action_carries_directive

        assert not _action_carries_directive("核验股价跌破20元后基金是否退出前十大股东")
        assert not _action_carries_directive("核对产品价格跌破20元后订单兑现进度")
        assert not _action_carries_directive("核验毛利率是否跌破披露阈值")
        # 直接交易句：连接词与标点组合仍紧邻执行动作
        assert _action_carries_directive("跌破20元立即退出")
        assert _action_carries_directive("跌破20元后立即退出")
        assert _action_carries_directive("跌破20元，立即退出")
        assert _action_carries_directive("跌破20元就退出")
        assert _action_carries_directive("跌破20元退出")
        assert _action_carries_directive("跌破20元，清仓离场")
        assert _action_carries_directive("增持至4%")
        assert _action_carries_directive("T1-R 触发后按计划右侧确认")
        # 经理真实入口：合法核验保留为待定跟踪事项，执行指令逐条拒绝
        manager = {
            **_MANAGER,
            "money_paths": [
                {"name": "股东名单路径", "win_rate": "约40%",
                 "playbook": "季报披露后核对股东名册。",
                 "verifications": [{"action": "核验股价跌破20元后基金是否退出前十大股东", "event_ref": 0}]},
            ],
        }
        view = build_view("协创数据", "300857", "2026-11-28T22:45:00", [], _dims(), [], report_id="r131", manager=manager)
        md = render_markdown(view)
        assert "核验股价跌破20元后基金是否退出前十大股东" in md

    def test_real_gapped_six_dim_warning_single_version_and_replay_note(self):
        """#114 终检：真实 build_six_dim 缺项评分（10 项缺口）——评分版本只在
        版本行一次（warning 同源版本头剥除、具体缺口保留），验证/回放说明
        （结算日期 + 偏离即迭代权重）只在评分表一句；六维 warnings 载荷不变。"""
        from src.deep_research_dims.context import SharedContext
        from src.deep_research_dims.six_dim import build_six_dim

        ctx = SharedContext(stock_code="600519", stock_name="样本", as_of="2026-10-09")
        ctx.quote = {"price": 13.0}
        ctx.history = [
            {"date": f"2022-{1 + i // 30:02d}-{1 + i % 28:02d}", "close": 10.0 + (i % 7) * 0.1}
            for i in range(1050)
        ]
        ctx.fundamental = {"pe_ttm": 25.0, "pb": 5.0}
        real = build_six_dim(ctx, {}, None)
        assert real.scoring_version == "v2.2"
        assert any(w.startswith("评分框架 v2.2：") for w in real.warnings)  # 真实形态
        dims = _dims()
        dims["six_dim"] = real
        md = render_markdown(build_view("样本", "300260", "2026-10-13", [], dims, [], manager=_MANAGER))
        score_section = md.split("## 五、评分表")[1].split("## 六、分项依据")[0]
        assert md.count("v2.2") == 1 and "v2.2" in score_section  # 版本只在版本行
        assert "项指标缺数据按纪律记中性分" in score_section  # 具体缺口保留
        assert "评分框架 v2.2：" not in score_section  # 同源版本头不再重复
        assert md.count("结算验证") == 1 and md.count("回放") == 1
        assert "偏离即迭代权重" in score_section  # 独有说明与日期合为一次

    def test_degraded_signal_with_target_price_states_real_reason_not_placeholder(self):
        """终检任务 5：真实 build_signal_dim 形态（有机构目标价、缺现价 →
        degraded）——首屏核心逻辑复用真实降级原因并说明评级/操作建议不可用，
        置信度不打印占位「低」，附录不把占位「中性｜低」当信号；机构目标价
        等估值依据与 skipped 区别保留，API 终读传入值不变。"""
        dims = _dims()
        dims["signal"] = dims["signal"].model_copy(update={
            "status": "degraded",
            "degraded_reason": "当前价格缺失或无效，无法计算参考价差",
            "rating": "中性", "confidence": "低", "target_price": 32.32,
            "one_sentence": "已有机构目标价参考，但当前价格不可用，暂不形成综合信号。",
            "narrative": "估值来源见情景维度；缺少现价不计算价差或买卖评级。",
        })
        dims["scenarios"] = dims["scenarios"].model_copy(update={
            "valuation_basis": "analyst_consensus", "target_price": 32.32,
        })
        api_final = "终读总结不应被渲染回退改写"
        view = build_view("样本", "300260", "2026-11-20", [], dims, [],
                          final_conclusion=api_final, manager=_MANAGER)
        assert view["final_conclusion"] != api_final  # 非投资可用时走真实原因回退
        md = render_markdown(view)
        front = md.split("## 一、结论")[0]
        appendix = md.split("## 附录")[1]
        assert "当前价格缺失或无效，无法计算参考价差" in front
        assert "未提供综合评级或操作建议" in front
        assert "置信度：" not in front
        assert "置信度：低" not in md
        assert "机构目标价综合值：**32.32 元**" in front  # 估值有效数字保留
        assert "信号：中性 ｜ 低" not in appendix
        assert "当前价格缺失或无效，无法计算参考价差" not in appendix
        # skipped 区别保留：主动未选仍是「未选择生成」语义
        dims_skipped = _dims()
        dims_skipped["signal"] = DIM_MODELS["signal"](status="skipped")
        md_skipped = render_markdown(build_view("样本", "300260", "2026-11-20", [], dims_skipped, [], manager=_MANAGER))
        assert "本次未选择生成信号维度" in md_skipped
        assert "信号未完整完成" not in md_skipped
