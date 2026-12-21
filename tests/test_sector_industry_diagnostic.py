# -*- coding: utf-8 -*-
"""板块维度行业来源契约测试（600519 真实验收二轮收敛）。

真实验收证实：第一次真实报告的行业批次确实命中 ``industry_metadata_missing``
（供应商返回行业名称但未回显级别/截止日期），且独立探针证明同一生产解析在
回显齐全时正常工作（供应商行为不稳定，非解析键名缺陷）。

契约：
1. 正式行业记录资格保持严格——名称+级别/截止日期齐备且无错误才作行业提示、
   进维度正式事实、允许 sector ok；未回显元数据的名称不覆盖合格 Choice、
   不提升评分、不改变受限状态，仅以 ``industry_name_unverified`` 载入并列为
   低优先级未核验提示（叙述尾部），完整正式记录优先。
2. 行业批次真实失败原因可诊断——sector 缺口/降级原因透出 research.errors 与
   基本面顶层 errors 中 ``ifind:industry:*`` / ``choice:industry:*`` /
   ``ifind:current_info:*`` 的人话映射（Choice 域复用 scenarios_dim 既有映射）；
   预算耗尽批次未发出同样有 ``ifind:current_info:budget_exhausted`` 诊断；
   无诊断时保持「所属行业未取得」不造原因。披露只含受控码映射，未知码按
   未分类处理，不透传未经校验的供应商字符串。
"""

from __future__ import annotations

from src.deep_research_dims.context import SharedContext
from src.deep_research_dims.sector_dim import build_sector_dim


def _ctx(fundamental: dict) -> SharedContext:
    return SharedContext("600519", "贵州茅台", "2026-12-21", fundamental=fundamental)


class TestStrictFormalIndustryPolicy:
    def test_qualified_record_still_official_fact(self):
        ctx = _ctx({
            "industry_hint": "食品饮料",
            "research": {
                "industry_ifind": {
                    "source": "ifind", "system": "sw", "classification_version": None,
                    "level": "一级行业", "code": "C15", "name": "食品饮料",
                    "as_of": "2026-12-18", "errors": [],
                },
            },
        })
        dim = build_sector_dim(ctx)
        assert dim.status == "ok"
        assert len(dim.retained_facts) == 1
        assert "级别/截止日期未回显" not in dim.retained_facts[0].qualification

    def test_metadata_missing_name_not_hint_not_fact_still_degraded(self):
        """级别/截止日期未回显：不覆盖 hint、不进正式事实、sector 仍受限。

        fixture 用 base.py 写入后的形状：metadata_missing 名称落在独立提示键
        ``industry_name_unverified``，正式 ``industry_ifind`` 键不出现。
        """
        ctx = _ctx({
            "research": {
                "industry_name_unverified": {"name": "食品饮料", "source": "ifind",
                                             "errors": ["industry_metadata_missing"]},
            },
        })
        dim = build_sector_dim(ctx)
        assert dim.status == "degraded"
        assert dim.sector_hint == ""
        assert dim.retained_facts == []
        assert dim.data_gaps[0].startswith("所属行业未取得")
        # 低优先级未核验提示进叙述，供人工核对
        assert "食品饮料" in dim.narrative
        assert "未作为正式行业采用" in dim.narrative
        assert "未核验" in dim.narrative

    def test_unverified_name_does_not_upgrade_score_or_status(self):
        ctx = _ctx({
            "research": {
                "industry_name_unverified": {"name": "食品饮料", "source": "ifind",
                                             "errors": ["industry_metadata_missing"]},
            },
        })
        dim = build_sector_dim(ctx)
        assert dim.status == "degraded"
        assert dim.sector_hint == ""
        assert dim.retained_facts == []
        assert dim.degraded_reason is not None and "所属行业未取得" in dim.degraded_reason

    def test_conflicted_record_no_hint_no_fact_no_unverified_note(self):
        """含拒绝错误码（未来日期）的名称不进提示通道（无证据不提升）。"""
        ctx = _ctx({
            "research": {
                "errors": ["ifind:industry:industry_time_in_future"],
            },
        })
        dim = build_sector_dim(ctx)
        assert dim.status == "degraded"
        assert dim.retained_facts == []
        assert "未作为正式行业采用" not in dim.narrative
        assert "供应商未来日期" in dim.data_gaps[0]

    def test_choice_hint_not_overridden_by_unverified_ifind(self):
        """合格 Choice 行业不被未回显元数据的 iFinD 名称覆盖（正式记录优先）。"""
        ctx = _ctx({
            "industry_hint": "通信",
            "research": {
                "industry": {"HISSW2021": "通信"},
                "industry_name_unverified": {"name": "电子", "source": "ifind",
                                             "errors": ["industry_metadata_missing"]},
            },
        })
        dim = build_sector_dim(ctx)
        assert dim.status == "ok"
        assert dim.sector_hint == "通信"
        assert dim.retained_facts == []  # iFinD 记录不满足正式资格，不进事实
        assert "电子" in dim.narrative and "未核验" in dim.narrative


class TestIndustryGapDiagnostic:
    def test_ifind_error_note_surfaced_in_gap_and_reason(self):
        ctx = _ctx({"research": {"errors": ["ifind:industry:no_sw_industry"]}})
        dim = build_sector_dim(ctx)
        assert dim.status == "degraded"
        assert dim.data_gaps == [
            "所属行业未取得（iFinD 行业批次：iFinD 批次未返回申万行业列）"
        ]
        assert dim.degraded_reason == (
            "所属行业未取得（iFinD 行业批次：iFinD 批次未返回申万行业列）"
            "，不能用公司名代替板块"
        )

    def test_ifind_current_info_batch_failure_surfaced(self):
        """批次整体失败（ifind:current_info）从基本面顶层 errors 透出。"""
        ctx = _ctx({
            "errors": ["ifind:current_info:timeout"],
        })
        dim = build_sector_dim(ctx)
        assert dim.status == "degraded"
        assert dim.data_gaps == [
            "所属行业未取得（iFinD 当前资料批次：iFinD 当前资料批次查询超时）"
        ]

    def test_budget_exhausted_note_surfaced(self):
        ctx = _ctx({
            "research": {"errors": ["ifind:current_info:budget_exhausted"]},
        })
        dim = build_sector_dim(ctx)
        assert "本次取数预算已用尽" in dim.data_gaps[0]
        assert "批次未发出" in dim.data_gaps[0]

    def test_choice_error_uses_shared_mapping(self):
        ctx = _ctx({"research": {"errors": ["choice:industry:timeout"]}})
        dim = build_sector_dim(ctx)
        assert dim.data_gaps == ["所属行业未取得（Choice 行业查询：Choice查询超时）"]

    def test_noncontrolled_fragment_not_echoed(self):
        """非受控格式不透传到披露（按未分类处理，不回显原始字符串）。"""
        ctx = _ctx({
            "research": {"errors": ["ifind:industry:供应商返回了<脚本>异常文本"]},
        })
        dim = build_sector_dim(ctx)
        assert "供应商返回了" not in dim.data_gaps[0]
        assert "unclassified_reason" in dim.data_gaps[0]

    def test_unknown_controlled_code_kept_verbatim(self):
        ctx = _ctx({"research": {"errors": ["choice:industry:provider_503"]}})
        dim = build_sector_dim(ctx)
        # http_5xx 形态是 SourceReadError 白名单内的受控码，可回显
        assert "provider_503" in dim.data_gaps[0]

    def test_no_diagnostic_keeps_plain_gap(self):
        dim = build_sector_dim(_ctx({}))
        assert dim.data_gaps == ["所属行业未取得"]
        assert dim.degraded_reason == "所属行业未取得，不能用公司名代替板块"
