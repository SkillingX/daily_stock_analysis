# -*- coding: utf-8 -*-
"""研报体 v2 回归测试：经理终稿（manager_writeup）+ v2 模板渲染 + 渲染层修复。

全部离线（fake LLM / 无网络）。
"""

from __future__ import annotations

import json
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
    assert "依据不完整" in markdown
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
                "market": "盘面解读", "valuation": "估值锚从哪里来",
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
        # issue #114：内容概括不再是首屏节；独有合格概括落结论节正文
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
        assert "营收同比增速：数据缺失" in md
        assert "剪刀差（营收-净利增速差）：-3.5%" in md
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
        # issue #115 审查收敛：旧「三条赚钱路径」节移除，老形态 playbook 保全为待定事项
        assert "## 三条赚钱路径" not in md
        assert md.count(
            "| 待定 | 财报验证驱动（路径跟踪事项） | — | 三季报毛利率≥33%右侧介入，持有至年报。看订单变现重估。 |"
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
        self.systems: list = []
        self.facts: list = []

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


def _dims_with_xiechuang_calendar() -> dict:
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


class TestEventPlanFollowNoteStates:
    """issue #115 验收 3：表尾按规则计划实际状态说明一次。"""

    def _note(self, plan) -> str:
        from src.deep_research_dims.render import _event_plan_follow_note

        return _event_plan_follow_note(plan)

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
        assert "本节研究尚未完整完成" in section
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
        assert "置信度：不可用（未选信号）" in front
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

    def test_atr_eight_bp_equal_entry_and_secondary_falls_to_watch(self):
        """ATR=0.008、现价=支撑=10 → 首批=补仓=10.0 被严格边界判观察（规格：
        止损 < 补仓 < 首批），事件表尾注同判。"""
        from src.schemas.deep_research_dims import EventPlan

        plan = self._real_plan(10.0, 10.0, amplitude=0.004)
        assert plan.sniper_points is None
        dims = _dims()
        dims["plan"] = plan
        dims["intel"] = dims["intel"].model_copy(
            update={"event_calendar": [EventPlan(event="年报披露", date="2027-04-30")]}
        )
        md = render_markdown(build_view("fixture", "300260", "2026-10-13", [], dims, [], manager=_MANAGER))
        assert "回落站稳支撑 10.0 且量比放大" in md
        assert "| T1-L |" not in md
        assert "仅有观察条件" in md  # 事件表尾注观察分支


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
        assert "信号未完整完成（当前价格缺失或无效，无法计算参考价差）" in front
        assert "综合评级依据不完整" in front
        assert "置信度：不可用（信号未完整完成）" in front
        assert "置信度：低" not in md
        assert "机构目标价综合值：**32.32 元**" in front  # 估值有效数字保留
        assert "信号：中性 ｜ 低" not in appendix
        assert "信号：未完整完成（当前价格缺失或无效，无法计算参考价差）" in appendix
        # skipped 区别保留：主动未选仍是「未选择生成」语义
        dims_skipped = _dims()
        dims_skipped["signal"] = DIM_MODELS["signal"](status="skipped")
        md_skipped = render_markdown(build_view("样本", "300260", "2026-11-20", [], dims_skipped, [], manager=_MANAGER))
        assert "本次未选择生成信号维度" in md_skipped
        assert "信号未完整完成" not in md_skipped
