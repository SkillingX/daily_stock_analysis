# -*- coding: utf-8 -*-
"""产业链解析契约测试（真实报告反例：us_china_chain 显式不适用字符串）。

真实验收（600519 白酒，2026-12-21）：提示词允许低相关行业省略 us_china_chain，
模型把「省略」理解成在该字段写字符串说明，SupplyChain 契约校验失败导致整维
degraded，合法产业链内容（定位/图谱/瓶颈等）全部丢弃。

契约（三轮收敛）：只有**简短独立的不适用声明**（fullmatch，声明词锚定开头、
全部片段拒绝换行）且不含转折后缀（「不适用，但美国客户贡献三成」）与实质
双链关系词（制裁/关税等）时，才按 schema 既有语义取 None（Optional[
USChinaChain]=None 即表示无中美双链分析）。披露用固定文案，不嵌入模型原文
（模型原文换行/长文不进报告 Markdown）；「并不是不适用」等双重否定、「不能
省略」等否定式与坏形状仍走契约失败，不放宽全局契约。
"""

from __future__ import annotations

from typing import Any

import pytest

from src.agent.deep_research.orchestrator import (
    _US_CHAIN_NA_NOTE,
    _parse_supply_chain,
)
from src.deep_research_dims.render import build_view, render_markdown
from tests.test_deep_research_dims import _all_default_dims


# 真实验收反例的输入形状：us_china_chain 是字符串说明，其余字段合法。
_REAL_REPORT_PAYLOAD: dict[str, Any] = {
    "company_position": "白酒酿造商，产业链中游，上游高粱/小麦/包装材料，下游经销渠道",
    "chain_map": [
        {"level": "上游", "companies": ["高粱供应商", "包装材料"], "concentration": "分散"},
        {"level": "下游", "companies": ["经销渠道"]},
    ],
    "chokepoints": [],
    "upstream": ["高粱", "包装材料"],
    "downstream": ["经销商"],
    "bargaining_power": "品牌强议价",
    "us_china_chain": "低相关行业（白酒）与中美贸易摩擦关联度低，us_china_chain省略",
    "verification_status": "partial",
}


def _payload(**overrides: Any) -> dict[str, Any]:
    data = dict(_REAL_REPORT_PAYLOAD)
    data.update(overrides)
    return data


class TestExplicitNotApplicableString:
    def test_real_report_shape_keeps_chain_and_discloses_na(self):
        """精确反例：简短独立声明不再毒化整维，合法产业链内容保留。"""
        dim, _ = _parse_supply_chain(_payload(), 3)
        assert dim.status == "ok"
        model = dim.supply_chain
        assert model is not None
        assert model.us_china_chain is None
        assert model.company_position.startswith("白酒酿造商")
        assert [node.level for node in model.chain_map] == ["上游", "下游"]
        assert list(model.upstream) == ["高粱", "包装材料"]
        assert model.bargaining_power == "品牌强议价"
        assert dim.verification_status == "partial"
        # 固定披露文案，不嵌入模型原文
        assert dim.narrative == _US_CHAIN_NA_NOTE
        assert "us_china_chain省略" not in dim.narrative
        assert "\n" not in dim.narrative

    def test_short_independent_declarations_accepted(self):
        for note in (
            "不适用",
            "不涉及",
            "无需提供",
            "与中美双链关联度低",
            "us_china_chain因低相关省略",
            "该行业与中美双链不适用",
            "低相关行业（白酒），us_china_chain省略",
        ):
            dim, _ = _parse_supply_chain(_payload(us_china_chain=note), 1)
            assert dim.supply_chain is not None
            assert dim.supply_chain.us_china_chain is None
            assert dim.narrative == _US_CHAIN_NA_NOTE, note

    def test_null_and_absent_do_not_disclose(self):
        for payload in (_payload(us_china_chain=None),
                        {k: v for k, v in _payload().items() if k != "us_china_chain"}):
            dim, _ = _parse_supply_chain(payload, 1)
            assert dim.supply_chain is not None
            assert dim.supply_chain.us_china_chain is None
            assert dim.narrative == ""

    def test_valid_object_still_binds(self):
        chain = {
            "role": "受关税影响较小",
            "substitution_progress": "不适用",
            "sanction_risk": "低",
            "dual_chain_impact": "有限",
        }
        dim, _ = _parse_supply_chain(_payload(us_china_chain=chain), 1)
        assert dim.supply_chain is not None
        assert dim.supply_chain.us_china_chain is not None
        assert dim.supply_chain.us_china_chain.role == "受关税影响较小"
        assert dim.narrative == ""


class TestContractNotRelaxed:
    @pytest.mark.parametrize("bad", [
        # 三轮复审反例：转折后缀与双重否定
        "不适用，但美国客户贡献三成",  # 转折后缀实质判断
        "并不是不适用",  # 双重否定 = 适用
        # 二轮复审反例：否定式与实质关系内容
        "不能省略，请补充完整对象",  # 纯否定（无实质词）
        "us_china_chain不能省略，本行业受出口管制影响显著",
        "不适用于白酒，但本标的有制裁风险",
        "并非低相关，存在关税敞口",
        "低相关行业，但存在替代风险与实体清单压力",
        # 换行不得进披露（模型原文换行不得改变报告 Markdown 结构）
        "低相关\n本行业受制裁影响",
        "不适用\n\n（补充段落）",
        # 长文不是简短独立声明
        "低相关，" + "补充说明文字" * 100,
        # 无声明词的普通文本与坏形状
        "上下游一体化布局，覆盖原料到渠道",
        123,
    ])
    def test_non_na_shapes_still_fail_contract(self, bad):
        with pytest.raises(ValueError, match="产业链契约校验失败"):
            _parse_supply_chain(_payload(us_china_chain=bad), 1)

    def test_dict_missing_role_still_fails(self):
        with pytest.raises(ValueError, match="产业链契约校验失败"):
            _parse_supply_chain(
                _payload(us_china_chain={"substitution_progress": "无 role 字段"}), 1
            )


class TestReportMarkdownRenderRegression:
    """报告 Markdown 渲染回归：固定披露文案经既有模板渲染为单行正文，
    模型原文不进报告。用既有 fixtures/模板（_all_default_dims + 双模板），
    不拉大范围。"""

    @pytest.mark.parametrize('template', ['deep_research_report_v2.j2', 'deep_research_dual_track.j2'])
    def test_na_disclosure_renders_fixed_copy_without_model_text(self, template):
        dim, _ = _parse_supply_chain(_payload(), 3)
        dims = _all_default_dims()
        dims["supply_chain"] = dim
        markdown = render_markdown(
            build_view('贵州茅台', '600519', 'fixture', [], dims, []),
            template_name=template,
        )
        # 固定文案进入产业链小节（单行披露）
        assert _US_CHAIN_NA_NOTE in markdown
        assert "中美双链分析未适用" in markdown
        # 模型原文与其任何片段不进报告
        assert "us_china_chain省略" not in markdown
        assert "白酒）与中美贸易摩擦" not in markdown
        # 披露行是完整单行（无换行注入产生的断行/新块）
        disclosure_lines = [line for line in markdown.splitlines() if "中美双链分析未适用" in line]
        assert len(disclosure_lines) == 1
        assert disclosure_lines[0].endswith("未提供结构化关系。")

    def test_contract_failed_note_never_reaches_report(self):
        """含换行的原文在解析层契约失败，任何模型原文都不可能进入渲染输入。"""
        dims = _all_default_dims()
        dims["supply_chain"] = dims["supply_chain"].model_copy(update={"narrative": _US_CHAIN_NA_NOTE})
        markdown = render_markdown(
            build_view('贵州茅台', '600519', 'fixture', [], dims, []),
            template_name='deep_research_dual_track.j2',
        )
        assert markdown.count("中美双链分析未适用") == 1
