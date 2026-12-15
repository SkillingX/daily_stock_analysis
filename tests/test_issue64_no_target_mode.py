# -*- coding: utf-8 -*-
"""Issue #64 非估值模式：目标价成功空覆盖 + 合格非估值证据 → 情景/结论/信号完成。

规格 2.2：Choice 目标价查询成功、契约有效但窗口无可追溯目标价，且所用非估值
核心输入/研究/守卫正常时，三项 ok 并从 missing_layers 移除；valuation_basis=none，
目标价/EV/收益空间/价值区间为空；无概率时结构化 scenarios=[]，不伪造概率/EV；
查询错误、非法/过期读数、证据不足、模型失败仍真实降级；有效目标价路径回归。

测试走真实构建 → 编排证据包 → 结论/信号 → guardrail → 经理终稿 → 渲染入口；
只替换外部传输（socket/Choice 原生），配置经 empty.env 隔离，缓存落 tmp。
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any, Dict, List, Optional, cast

import pytest

from src.agent.llm_adapter import LLMResponse
from src.deep_research_dims.context import SharedContext
from src.deep_research_dims.scenarios_dim import build_scenarios_dim
from src.schemas.deep_research_dims import ScenariosDim
from tests.test_choice_integration import choice_transport


@pytest.fixture(autouse=True)
def _offline_isolation(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """确定性隔离（R6 统一要求）：socket 与 Choice 原生传输 fail-on-outbound、缓存落 tmp。"""
    import socket

    monkeypatch.setenv("LITELLM_TELEMETRY", "False")
    # litellm import 时默认拉远端 model cost map；本地副本零出站。
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    # 无凭据确定性配置（协调者实测口径）：fresh Config(choice) + 禁 iFinD。
    from src.config import Config

    config = Config(data_source_profile="choice", enable_ifind_mcp=False, deep_research_cross_validate=False)
    monkeypatch.setattr(Config, "_instance", config)
    from data_provider.choice_adapter import ChoiceAdapter
    from src.deep_research_dims import dim_cache

    def no_connect(self: Any, address: Any) -> None:
        raise AssertionError(f"unexpected outbound socket connect: {address!r}")

    def no_connect_ex(self: Any, address: Any) -> Any:
        raise AssertionError(f"unexpected outbound socket connect_ex: {address!r}")

    def no_create_connection(address: Any, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"unexpected outbound create_connection: {address!r}")

    monkeypatch.setattr(socket.socket, "connect", no_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", no_connect_ex)
    monkeypatch.setattr(socket, "create_connection", no_create_connection)

    def no_native(method: str, args: Any, options: Any, deadline: Any) -> Dict[str, Any]:
        raise AssertionError(f"unexpected Choice native request: {method}")

    monkeypatch.setattr(ChoiceAdapter, "_native_request", staticmethod(no_native))
    monkeypatch.setattr(dim_cache, "_CACHE_DIR", str(tmp_path / "dim_cache"))


def _ctx(research: Optional[Dict[str, Any]] = None) -> SharedContext:
    ctx = SharedContext(stock_code="300398", stock_name="飞凯材料", as_of="2026-10-29T15:00:00")
    ctx.quote = {"price": 20.0}
    ctx.fundamental = {
        "pe_ttm": 40.0,
        "pb": 3.0,
        "research": research if research is not None else {
            "source": "choice",
            "as_of": "2026-10-29",
            "target_window_days": 180,
            "targets": {},
            "errors": [],
        },
    }
    return ctx


def _evidence_pack(**overrides: Any) -> Dict[str, Any]:
    pack: Dict[str, Any] = {
        "industry_space": "盘面根因：材料订单回暖；机制：下游补库；量级：正面利好",
        "competitive_evolution": "公司在中端市场地位稳固，成本曲线位于行业左侧。",
        "catalysts": ["年报披露（2027-04）", "新产品验证（日期未知）"],
        "risks": ["上游原料价格波动", "客户集中度较高"],
    }
    pack.update(overrides)
    return {k: v for k, v in pack.items() if v}


def _choice_target_research(
    targets: Optional[Dict[str, Any]] = None,
    errors: Optional[list] = None,
    as_of: str = "2026-10-29",
    window_days: Any = 180,
) -> Dict[str, Any]:
    """Choice 目标价 research 块（默认：查询成功、窗口无覆盖）。"""
    return {
        "source": "choice",
        "as_of": as_of,
        "target_window_days": window_days,
        "targets": targets if targets is not None else {},
        "errors": errors or [],
    }


# ---------------------------------------------------------------------------
# scenarios：合法非估值分支 / 真实错误 / 证据不足
# ---------------------------------------------------------------------------


def test_scenarios_ok_on_qualitative_branch_without_target() -> None:
    dim = build_scenarios_dim(_ctx(), 20.0, _evidence_pack(), None)
    assert dim.status == "ok", dim.degraded_reason
    assert dim.valuation_basis == "none"
    assert dim.target_price is None
    assert dim.expected_value is None
    assert dim.analyst_target is None
    assert dim.scenarios is not None and dim.scenarios.scenarios == [], "无概率不创建结构化情景"
    assert dim.probability_sum == 0.0
    assert "非估值" in dim.narrative
    assert "2026-10-29" in dim.narrative, "范围说明带实际查询时点"
    # 定性内容承载在现有字段
    assert dim.scenarios.catalysts and dim.scenarios.risks
    assert dim.scenarios.industry_space


def test_scenarios_empty_or_blank_evidence_still_degraded() -> None:
    """整体定性内容为空/空白不算正常：维持降级；一条实际非空内容即合格。

    B5 统一谓词不数槽位、不设长度门槛：一份完成研究的一条实质风险合法；
    空包、空白字符串与仅状态字段的空壳不放行。
    """
    dim = build_scenarios_dim(_ctx(), 20.0, None, None)
    assert dim.status == "degraded"
    blank = build_scenarios_dim(_ctx(), 20.0, {"catalysts": ["", "  "], "risks": []}, None)
    assert blank.status == "degraded", "空白条目不构成实质内容"
    status_only = build_scenarios_dim(_ctx(), 20.0, {"industry_space": None, "risks": []}, None)
    assert status_only.status == "degraded", "仅状态/空字段的空壳不放行"
    thin = build_scenarios_dim(_ctx(), 20.0, {"catalysts": ["唯一一条实质风险"]}, None)
    assert thin.status == "ok", thin.degraded_reason


def test_scenarios_target_query_error_still_degraded() -> None:
    """查询错误（超时/额度）不得转换为"无覆盖"：维持降级与真实原因。"""
    research = _choice_target_research(errors=["choice:targets:timeout"])
    dim = build_scenarios_dim(_ctx(research), 20.0, _evidence_pack(), None)
    assert dim.status == "degraded"
    assert "尚未取得" in (dim.degraded_reason or "")


def test_scenarios_target_error_without_targets_key_keeps_real_cause() -> None:
    """生产适配器在查询失败时不写入 targets 键：真实原因不得被契约异常文案掩盖。"""
    research = _choice_target_research(errors=["choice:targets:quota_exhausted"])
    research.pop("targets")
    dim = build_scenarios_dim(_ctx(research), 20.0, _evidence_pack(), None)
    assert dim.status == "degraded"
    assert "额度" in (dim.degraded_reason or "")


def test_scenarios_stale_snapshot_without_valid_reference_degrades() -> None:
    """目标价读数过期（快照日超出允许窗）：不进入非估值 ok。"""
    research = _choice_target_research(targets={"RATINGTARGETPRICE": 25.0}, as_of="2026-10-20")
    dim = build_scenarios_dim(_ctx(research), 20.0, _evidence_pack(), None)
    assert dim.status == "degraded"
    assert "过期" in (dim.degraded_reason or "")


def test_scenarios_missing_as_of_or_window_marker_degrades() -> None:
    """快照无日期/缺 targets 标识的"成功空覆盖"不构成有效空覆盖。"""
    no_as_of = _choice_target_research(as_of="")
    dim = build_scenarios_dim(_ctx(no_as_of), 20.0, _evidence_pack(), None)
    assert dim.status == "degraded"
    research_no_targets_key = _choice_target_research()
    research_no_targets_key.pop("targets")
    dim = build_scenarios_dim(_ctx(research_no_targets_key), 20.0, _evidence_pack(), None)
    assert dim.status == "degraded", "缺 targets 标识不能当作已确认的无覆盖"
    no_window = _choice_target_research()
    no_window.pop("target_window_days")
    dim = build_scenarios_dim(_ctx(no_window), 20.0, _evidence_pack(), None)
    assert dim.status == "degraded", "缺窗口标识不能当作已确认的无覆盖"


def test_scenarios_stale_empty_coverage_degrades() -> None:
    """R7 反例：空覆盖但快照陈旧（6 个交易日前）→ 不是可信的当日空覆盖。"""
    research = _choice_target_research(targets={}, as_of="2026-10-20")
    dim = build_scenarios_dim(_ctx(research), 20.0, _evidence_pack(), None)
    assert dim.status == "degraded"


def test_scenarios_invalid_window_days_degrades() -> None:
    """R7 反例：target_window_days=0 的空覆盖——有效目标价契约是 180 日。"""
    research = _choice_target_research(targets={}, window_days=0)
    dim = build_scenarios_dim(_ctx(research), 20.0, _evidence_pack(), None)
    assert dim.status == "degraded"


def test_scenarios_partial_target_bounds_not_confirmed_empty_coverage() -> None:
    """部分/不一致读数（有边界无综合值）不是已确认无覆盖：降级并如实说明，不猜均值。"""
    research = _choice_target_research(
        targets={"RATINGTARGETPRICE": None, "RATINGTARGETPRICEMIN": 20.0, "RATINGTARGETPRICEMAX": 40.0},
    )
    dim = build_scenarios_dim(_ctx(research), 20.0, _evidence_pack(), None)
    assert dim.status == "degraded"
    assert "部分或不一致读数" in (dim.degraded_reason or "")
    research_min_only = _choice_target_research(targets={"RATINGTARGETPRICEMIN": 20.0})
    dim = build_scenarios_dim(_ctx(research_min_only), 20.0, _evidence_pack(), None)
    assert dim.status == "degraded"


def test_scenarios_valid_target_keeps_existing_ok_path() -> None:
    research = _choice_target_research(
        targets={"RATINGTARGETPRICE": 25.0, "RATINGTARGETPRICEMIN": 22.0, "RATINGTARGETPRICEMAX": 28.0},
    )
    dim = build_scenarios_dim(_ctx(research), 20.0, _evidence_pack(), None)
    assert dim.status == "ok"
    assert dim.valuation_basis == "analyst_consensus"
    assert dim.target_price == 25.0


# ---------------------------------------------------------------------------
# conclusion / signal：真实构建链（scenarios → conclusion → signal）
# ---------------------------------------------------------------------------


def _conclusion_signal_chain(research: Optional[Dict[str, Any]] = None, evidence: Optional[Dict[str, Any]] = None):
    """真实构建链：scenarios（含贝叶斯/六维真实结构）→ conclusion → signal。夹具只有 28 根
    固定日线，六维周线样本不足时的有界历史补取用确定性空结果钉住（不向供应商出站），
    周线数据缺失的真实分支与评分保持不变。"""
    from unittest.mock import patch

    from src.deep_research_dims.bayesian_dim import build_bayesian_dim
    from src.deep_research_dims.conclusion_dim import build_conclusion_dim
    from src.deep_research_dims.signal_dim import build_signal_dim
    from src.deep_research_dims.six_dim import build_six_dim

    ctx = _ctx(research)
    ctx.history = [
        {"date": f"2026-09-{day:02d}", "open": 10, "high": 11, "low": 9, "close": 10.0 + day * 0.05, "volume": 1000}
        for day in range(1, 29)
    ]
    with patch("src.services.history_loader.load_history_df", return_value=(None, "fixture")):
        six_dim = build_six_dim(ctx, {}, None)
    bayesian = build_bayesian_dim(six_dim.model_dump(), [])
    scenarios = build_scenarios_dim(ctx, 20.0, evidence if evidence is not None else _evidence_pack(), None)
    conclusion = build_conclusion_dim(ctx, six_dim.model_dump(), bayesian.model_dump(), scenarios.model_dump())
    signal = build_signal_dim(ctx, conclusion.model_dump(), scenarios.model_dump())
    return scenarios, conclusion, signal


def test_chain_completes_on_qualitative_branch() -> None:
    scenarios, conclusion, signal = _conclusion_signal_chain()
    assert scenarios.status == "ok" and scenarios.valuation_basis == "none"
    assert conclusion.status == "ok", conclusion.degraded_reason
    assert conclusion.conclusion is not None
    assert conclusion.conclusion.action == "观察", "缺估值时行动保持观察/条件跟踪"
    assert conclusion.conclusion.value_range_1y is None and conclusion.conclusion.value_range_5y is None
    assert "非估值" in conclusion.narrative
    assert signal.status == "ok", signal.degraded_reason
    assert signal.rating == "中性" and signal.confidence == "低"
    assert signal.target_price is None and signal.expected_value is None
    assert "无目标价" in signal.one_sentence


def test_chain_still_degraded_when_scenarios_degraded() -> None:
    """目标价查询真实失败 → 情景降级 → 结论/信号连带降级（真实依赖契约）。"""
    research = _choice_target_research(errors=["choice:targets:quota_exhausted"])
    scenarios, conclusion, signal = _conclusion_signal_chain(research)
    assert scenarios.status == "degraded"
    assert conclusion.status == "degraded"
    assert conclusion.conclusion.action == "观察"
    assert signal.status == "degraded"


def test_chain_degraded_when_six_dim_has_no_usable_framework() -> None:
    """R7 反例：六维/贝叶斯空对象（无 dimension_total/后验结构）→ 结论/信号不得靠默认 50/0.5 自动成功。"""
    research = _choice_target_research()
    ctx = _ctx(research)
    from src.deep_research_dims.conclusion_dim import build_conclusion_dim
    from src.deep_research_dims.signal_dim import build_signal_dim

    scenarios = build_scenarios_dim(ctx, 20.0, _evidence_pack(), None)
    assert scenarios.status == "ok"
    conclusion = build_conclusion_dim(ctx, {}, {}, scenarios.model_dump())
    assert conclusion.status == "degraded", conclusion.degraded_reason
    signal = build_signal_dim(ctx, conclusion.model_dump(), scenarios.model_dump())
    assert signal.status == "degraded", "结论降级时信号不得单独 ok"


def _render_report(scenarios, conclusion, signal, manager=None, final_conclusion: str = "", intel=None):
    """真实构建链的三项装入其余默认维度，经 build_view→Markdown 成文（新报告展示层）。"""
    from src.deep_research_dims.render import build_view, render_markdown
    from src.schemas.deep_research_dims import DIM_IDS, DIM_MODELS

    dims = {key: DIM_MODELS[key]() for key in DIM_IDS}
    dims.update(scenarios=scenarios, conclusion=conclusion, signal=signal)
    if intel is not None:
        dims["intel"] = intel
    view = build_view(
        "飞凯材料", "300398", "2026-10-29T15:00:00", [], dims, [],
        manager=manager or {}, final_conclusion=final_conclusion,
    )
    return view, render_markdown(view)


def _conclusion_section(markdown: str) -> str:
    return markdown.split("## 一、结论", 1)[1].split("**规则作战计划**", 1)[0]


@pytest.mark.parametrize(
    "source, reason",
    [
        ("ifind", "iFinD 主源深度研究不查询机构目标价（截至 2026-10-29）"),
        ("choice", "Choice 在截至 2026-10-29 的近180日窗口无可追溯机构目标价"),
    ],
)
def test_non_valuation_scope_stated_once_in_new_report(source: str, reason: str) -> None:
    """非估值报告的范围说明只醒目出现一次：结论信号回退与走势情景回退里逐字重复的固定范围句、
    中性观察解释与情景尾句在展示层以原常量为同源键去掉，只留各自的独有内容（iFinD 未查询 /
    Choice 窗口无覆盖的来源理由、催化、独立技术计划说明）；首屏短口径与维度载荷原文不变。"""
    from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE, QUALITATIVE_SCENARIOS_TAIL
    from src.deep_research_dims.signal_dim import NEUTRAL_OBSERVATION_NOTE

    research = (
        {"source": "ifind", "as_of": "2026-10-29", "errors": []}
        if source == "ifind" else _choice_target_research()
    )
    scenarios, conclusion, signal = _conclusion_signal_chain(research)
    view, markdown = _render_report(scenarios, conclusion, signal)
    assert markdown.count("未取得可追溯目标价") == markdown.count(NON_VALUATION_SCOPE) == 1
    assert (
        f"> ⚠️ **范围说明**：{NON_VALUATION_SCOPE}信号为中性观察，不代表看多或看空。" in markdown
    ), "完整范围说明与一次中性观察解释由走势节醒目承载"
    assert markdown.count("不代表看多或看空") + markdown.count("不表示看多或看空") == 1
    assert QUALITATIVE_SCENARIOS_TAIL not in markdown
    # 回退叙事只留独有内容
    assert f"{reason}。" in markdown, "来源理由保留"
    assert "后续观察/催化" in markdown and "年报披露（2027-04）" in markdown, "催化保留"
    assert "独立技术计划仍按其原有证据与守卫执行。" in markdown, "独立技术计划说明保留"
    assert "估值口径：**非估值分析（无目标价，不提供收益空间）**" in markdown, "首屏短口径保留"
    # 附录交易参考：非估值观察不虚构「期望值 N/A」，评级/置信度照常保留
    assert "期望值 N/A" not in markdown
    assert f"- 信号：{signal.rating} ｜ {signal.confidence}" in markdown
    # 维度载荷原文逐字不变
    assert signal.narrative == (
        f"{NON_VALUATION_SCOPE}{NEUTRAL_OBSERVATION_NOTE}独立技术计划仍按其原有证据与守卫执行。"
    )
    assert scenarios.narrative.startswith(f"{NON_VALUATION_SCOPE}{reason}{QUALITATIVE_SCENARIOS_TAIL}")


def test_manager_scope_restatement_merges_with_authoritative_fallbacks() -> None:
    """经理稿在投资叙事与世界观叙事里复述固定范围句并带独有判断时：两个出口先精确清理，
    再与本来会渲染的权威回退按完整同句合并——来源主因、催化与独立技术说明不被顶掉，经理
    独有判断照常展示，范围说明仍只有模板一处，经理字段本身不被改写。"""
    from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE

    scenarios, conclusion, signal = _conclusion_signal_chain()
    investment = f"{NON_VALUATION_SCOPE}独有结论：订单回暖驱动观察。"
    worldview = f"{NON_VALUATION_SCOPE}独有催化：客户合同落地。"
    manager = {"section_narratives": {"investment": investment, "worldview": worldview}}
    view, markdown = _render_report(scenarios, conclusion, signal, manager)
    assert markdown.count(NON_VALUATION_SCOPE) == markdown.count("未取得可追溯目标价") == 1
    assert "独有结论：订单回暖驱动观察。" in markdown and "独有催化：客户合同落地。" in markdown
    assert "近180日窗口无可追溯机构目标价。" in markdown, "情景回退的来源主因仍在"
    assert "后续观察/催化" in markdown, "催化仍在"
    assert "独立技术计划仍按其原有证据与守卫执行。" in markdown, "信号回退的独立技术说明仍在"
    assert manager["section_narratives"] == {"investment": investment, "worldview": worldview}, "经理字段未被改写"
    narrative = view["investment_narrative"]
    assert narrative.index("独有结论：订单回暖驱动观察。") < narrative.index("独立技术计划仍按其原有证据与守卫执行。")


def test_manager_paragraph_with_scope_twice_around_unique_fact_kept() -> None:
    """同一段落里固定范围句出现两次、中间夹一条独有事实：守卫按已知固定句的全部出现让行
    （其余正文没有交易词则整块保留），展示层两次都去掉，只留独有事实与权威回退。"""
    from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE

    scenarios, conclusion, signal = _conclusion_signal_chain()
    investment = f"{NON_VALUATION_SCOPE}独有结论：订单回暖驱动观察。{NON_VALUATION_SCOPE}"
    view, markdown = _render_report(scenarios, conclusion, signal, {"section_narratives": {"investment": investment}})
    assert "独有结论：订单回暖驱动观察。" in markdown, "整块未被裸词守卫丢弃"
    assert markdown.count(NON_VALUATION_SCOPE) == 1
    assert "独立技术计划仍按其原有证据与守卫执行。" in markdown


@pytest.mark.parametrize("kind", ["scope", "tail-only", "plain-label", "template-label"])
def test_manager_paragraph_without_unique_content_falls_back(kind: str) -> None:
    """经理出口清理后没有任何完整句（只复述范围、只抄情景尾句、带模板标签的范围句）时
    视为空：回到权威回退，不留孤立句号或标签残片。"""
    from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE, QUALITATIVE_SCENARIOS_TAIL

    text = {
        "scope": NON_VALUATION_SCOPE,
        "tail-only": QUALITATIVE_SCENARIOS_TAIL,
        "plain-label": f"范围说明：{NON_VALUATION_SCOPE}",
        "template-label": f"⚠️ **范围说明**：{NON_VALUATION_SCOPE}",
    }[kind]
    scenarios, conclusion, signal = _conclusion_signal_chain()
    _, markdown = _render_report(scenarios, conclusion, signal, {
        "section_narratives": {"investment": text, "worldview": text},
    })
    assert markdown.count("未取得可追溯目标价") == 1
    assert "近180日窗口无可追溯机构目标价。" in markdown and "后续观察/催化" in markdown
    assert "独立技术计划仍按其原有证据与守卫执行。" in markdown
    assert "范围说明" not in _conclusion_section(markdown), "经理出口不留模板标签残片"


def test_scope_cleanup_only_tidies_removed_positions() -> None:
    """固定句清理只整理移除的位置：不相干证据句的句读与换行逐字不动。"""
    from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE

    scenarios, conclusion, signal = _conclusion_signal_chain()
    evidence = "前句证据保留原样 。\n第二行含，逗号与分号；\n"
    investment = f"{evidence}{NON_VALUATION_SCOPE}独有结论：订单回暖驱动观察。"
    view, _ = _render_report(scenarios, conclusion, signal, {"section_narratives": {"investment": investment}})
    assert view["investment_narrative"].startswith(f"{evidence}独有结论：订单回暖驱动观察。")


def test_non_valuation_manager_without_restatement_merges_authoritative_fallback() -> None:
    """合法非估值分支经理稿只给独有判断、没有复述范围时，仍与权威回退合并：iFinD/Choice
    来源主因、催化与独立技术说明都在，经理重复的独有判断只展示一次。"""
    research = {"source": "ifind", "as_of": "2026-10-29", "errors": []}
    scenarios, conclusion, signal = _conclusion_signal_chain(research)
    view, markdown = _render_report(scenarios, conclusion, signal, {
        "section_narratives": {
            "investment": "南区已完成现场检验。" * 3,
            "worldview": "冷链认证仍等正式处理。" * 3,
        },
    })
    assert markdown.count("南区已完成现场检验。") == 1 and markdown.count("冷链认证仍等正式处理。") == 1
    assert "iFinD 主源深度研究不查询机构目标价（截至 2026-10-29）。" in markdown, "来源主因仍在"
    assert "后续观察/催化" in markdown and "年报披露（2027-04）" in markdown, "催化仍在"
    assert "独立技术计划仍按其原有证据与守卫执行。" in markdown, "独立技术说明仍在"
    assert markdown.count("未取得可追溯目标价") == 1
    narrative = view["scenarios_narrative"]
    assert narrative.index("冷链认证仍等正式处理。") < narrative.index("iFinD 主源深度研究不查询机构目标价")


def test_valid_valuation_keeps_manager_first_without_fallback() -> None:
    """有效估值的报告沿用经理优先：经理叙事原样展示，不并入本不会渲染的回退叙事。"""
    research = _choice_target_research(
        targets={"RATINGTARGETPRICE": 25.0, "RATINGTARGETPRICEMIN": 22.0, "RATINGTARGETPRICEMAX": 28.0}
    )
    scenarios, conclusion, signal = _conclusion_signal_chain(research)
    assert scenarios.valuation_basis == "analyst_consensus" and signal.status == "ok"
    investment = "独有经理判断：订单回暖驱动观察。"
    worldview = "独有经理世界观：客户合同落地是钥匙事件。"
    view, markdown = _render_report(scenarios, conclusion, signal, {
        "section_narratives": {"investment": investment, "worldview": worldview},
    })
    assert view["investment_narrative"] == investment and view["scenarios_narrative"] == worldview
    assert "未取得可追溯目标价" not in markdown, "估值报告没有范围说明"


def test_manager_copy_of_scenario_risk_text_deduped_in_trend() -> None:
    """经理世界观逐字复制情景回退全文（含与消息面同源的风险段）再加独有判断时：在最终
    选中的走势文本上做同源去重——同源风险段位于独有句之前也整段匹配，独有风险与经理独有
    句保留。"""
    from src.schemas.deep_research_dims import DIM_MODELS
    from src.schemas.report_schema import Intelligence

    shared, independent = "上游原料价格波动", "客户集中度较高"
    scenarios, conclusion, signal = _conclusion_signal_chain()
    intel = DIM_MODELS["intel"]().model_copy(update={"intelligence": Intelligence(risk_alerts=[shared])})
    unique = "独有经理世界观：冷链认证仍等正式处理。"
    view, markdown = _render_report(scenarios, conclusion, signal, {
        "section_narratives": {"worldview": scenarios.narrative + unique},
    }, intel=intel)
    assert markdown.count(shared) == 1, "与消息面同源的风险原文只留消息面一份"
    assert markdown.count(independent) == 1 and markdown.count(unique) == 1
    assert markdown.count("近180日窗口无可追溯机构目标价。") == 1
    assert markdown.count("后续观察/催化") == 1 and markdown.count("未取得可追溯目标价") == 1


def _final_read_from_model(dims_source, response: str) -> str:
    """真实终读生成入口（_generate_final_conclusion）：模型原样返回给定响应。"""
    from types import SimpleNamespace

    from src.agent.deep_research.orchestrator import _generate_final_conclusion

    model = SimpleNamespace(call_text=lambda *args, **kwargs: SimpleNamespace(content=response))
    scenarios, conclusion, signal = dims_source
    from src.schemas.deep_research_dims import DIM_IDS, DIM_MODELS

    dims = {key: DIM_MODELS[key]() for key in DIM_IDS}
    dims.update(scenarios=scenarios, conclusion=conclusion, signal=signal)
    final = _generate_final_conclusion(model, "飞凯材料", "300398", dims, [])
    assert final == response, "raw 终读载荷不变"
    return final


def test_final_read_shows_fixed_scope_once_and_keeps_unique_sentences() -> None:
    """真实终读里带固定范围句与模板中性观察句时只在展示层各去掉重复：独有终读句保留、
    范围说明与中性观察解释仍只有模板一处；传入的终读总结与视图原样透传字段不变。"""
    from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE

    scenarios, conclusion, signal = _conclusion_signal_chain()
    response = (
        f"{NON_VALUATION_SCOPE}信号为中性观察，不代表看多或看空。四季报仍待复核。区域扩产依赖实际签约。"
    )
    final = _final_read_from_model((scenarios, conclusion, signal), response)
    view, markdown = _render_report(scenarios, conclusion, signal, final_conclusion=final)
    assert markdown.count("未取得可追溯目标价") == 1
    assert markdown.count("不代表看多或看空") == 1, "模板中性观察解释只出现一次"
    assert markdown.count("四季报仍待复核。") == 1 and markdown.count("区域扩产依赖实际签约。") == 1
    assert view["final_conclusion"] == final, "视图原样透传的终读字段（SSE/API 同源）不变"
    assert "四季报仍待复核。区域扩产依赖实际签约。" in view["final_note"]
    assert NON_VALUATION_SCOPE not in view["final_note"]


@pytest.mark.parametrize("action", ["立即退出。", "立即卖出。", "建议清仓。"])
def test_final_read_guard_sees_raw_sentence_boundaries(action: str) -> None:
    """终读守卫看未改写的原始句界：独有研究句后紧跟固定范围句再接指令时，指令仍是独立
    一句被守卫拦截（不因先删范围句粘回上一句而漏出）；清理在守卫之后按句做，前后研究句
    各留住原本句界，raw 终读不变。"""
    from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE

    scenarios, conclusion, signal = _conclusion_signal_chain()
    response = f"全年收入有待复核\n{NON_VALUATION_SCOPE}{action}省内订单仍需公告核验。"
    final = _final_read_from_model((scenarios, conclusion, signal), response)
    view, markdown = _render_report(scenarios, conclusion, signal, final_conclusion=final)
    assert markdown.count("未取得可追溯目标价") == 1
    assert action not in markdown and action[:-1] not in markdown
    assert "全年收入有待复核。省内订单仍需公告核验。" in view["final_note"], "前后研究句各留住原本句界"
    assert markdown.count("全年收入有待复核") == 1 and markdown.count("省内订单仍需公告核验") == 1
    assert view["final_conclusion"] == final == response


def test_manager_scope_reuse_keeps_trade_words_other_slots_and_valued_branch_guarded() -> None:
    """固定范围句的让行不放宽守卫：同一出口正文另有真实交易动作词仍整块拒绝（回退到信号
    叙事）；其它经理槽位与已估值分支沿用原裸词守卫，逐字含「买卖评级」的固定句照旧被拒。"""
    from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE

    scenarios, conclusion, signal = _conclusion_signal_chain()
    _, markdown = _render_report(scenarios, conclusion, signal, {
        "section_narratives": {"investment": f"{NON_VALUATION_SCOPE}跌破20元立即卖出。"},
        "executive_summary": f"{NON_VALUATION_SCOPE}独有概括。",
    })
    assert "跌破20元" not in markdown and "卖出" not in markdown
    assert "独有概括" not in markdown, "其它经理槽位不放行逐字固定句"
    assert "独立技术计划仍按其原有证据与守卫执行。" in markdown, "被拒的投资叙事回退到信号叙事"
    assert markdown.count(NON_VALUATION_SCOPE) == 1

    research = _choice_target_research(
        targets={"RATINGTARGETPRICE": 25.0, "RATINGTARGETPRICEMIN": 22.0, "RATINGTARGETPRICEMAX": 28.0}
    )
    scenarios, conclusion, signal = _conclusion_signal_chain(research)
    assert scenarios.valuation_basis == "analyst_consensus"
    _, markdown = _render_report(scenarios, conclusion, signal, {
        "section_narratives": {"investment": f"{NON_VALUATION_SCOPE}已估值分支的经理叙事。"},
    })
    assert "未取得可追溯目标价" not in markdown, "已估值分支不放行逐字固定句，也没有范围说明"
    assert "已估值分支的经理叙事" not in markdown


def _real_producer_report(calendar, risk_alerts, manager=None):
    """真实 producer 链：事件日历/风险警报 → _qualitative_evidence_pack → build_scenarios_dim，
    其余维度取默认，经 build_view 成文。返回 (view, markdown, scenarios)。"""
    from src.deep_research_dims.render import build_view, render_markdown

    dims = _real_producer_dims(calendar, risk_alerts)
    view = build_view("飞凯材料", "300398", "2026-10-29T15:00:00", [], dims, [], manager=manager or {})
    return view, render_markdown(view), dims["scenarios"]


def _trend(markdown: str) -> str:
    return markdown.split("## 三、走势", 1)[1].split("## 四、", 1)[0]


def test_calendar_catalyst_keeps_single_outlet_between_trend_and_event_table(tmp_path) -> None:
    """producer 按日历原始事件/日期生成的催化与事件表同源：事件行已展示完整实质日期（含上游
    只截掉固定截断提示的日期）与待定事件（日期未知）时催化只在事件表一份；日期正文或括号
    被守卫截断的催化保留在走势；独立催化与同名不同时间的催化不受影响。Markdown 与 PDF 同源。"""
    import re

    from pypdf import PdfReader

    from src.md2pdf import markdown_to_pdf_file
    from src.schemas.deep_research_dims import TRUNCATION_NOTE

    truncated_core = "预计2027年4月28日前披露且需以公告为准"[:24]
    unclosed = "未知(按A股规则需在2027年4月30日"
    # 同源三形态：完整短日期、上游末尾截断提示、待定事件
    _, markdown, scenarios = _real_producer_report(
        [("年度业绩预告", "2027-01-31"), ("年度报告披露", truncated_core + TRUNCATION_NOTE), ("新产品验证", "")],
        ["上游原料价格波动"],
    )
    assert "后续观察/催化" not in _trend(markdown), "三个同源催化都只在事件表"
    assert markdown.count("2027-01-31") == 1 and markdown.count("日期待定") == 1
    assert markdown.count(truncated_core) == 1, "上游截断的实质日期只留事件表一份"
    assert "年度业绩预告（2027-01-31）" in scenarios.narrative, "原始载荷不变"
    # 日期正文/括号会被守卫截掉的事件：催化保留在走势；经理稿里的独立催化与同名不同时间
    # 的催化不受影响；同源日期仍只留事件表一份
    independent = "独有催化：年度业绩预告（2027-02-15）与客户合同落地。"
    _, markdown, _ = _real_producer_report(
        [("限售股解禁", unclosed), ("年度业绩预告", "2027-01-31")],
        ["上游原料价格波动"],
        manager={"section_narratives": {"worldview": independent}},
    )
    trend = _trend(markdown)
    assert f"限售股解禁（{unclosed}）" in trend and "| 未知 |" in markdown
    assert independent in trend
    assert "年度业绩预告（2027-01-31）" not in trend and markdown.count("2027-01-31") == 1, "同源日期只留事件表一份"
    # PDF 与 Markdown 同源
    out = tmp_path / "report.pdf"
    assert markdown_to_pdf_file(markdown, str(out))
    pdf_text = re.sub(r"\s+", "", "".join(page.extract_text() or "" for page in PdfReader(str(out)).pages))
    assert pdf_text.count("2027-01-31") == 1 and "按A股规则需在2027年4月30日" in pdf_text


def _manager_worldview_report(dims, worldview):
    """真实 Wave B 入口（generate_manager_writeup）产出含给定世界观叙事的经理稿后成文。"""
    from unittest.mock import patch

    from src.deep_research_dims.manager_writeup import generate_manager_writeup
    from src.deep_research_dims.render import build_view, render_markdown

    def call_wave(adapter, system, facts, *, wave):
        return {"section_narratives": {"worldview": worldview}} if wave == "wave_b_main_sections" else {}

    with patch("src.deep_research_dims.manager_writeup._call_wave", call_wave):
        manager = generate_manager_writeup(object(), "飞凯材料", "300398", dims, [])
    view = build_view("飞凯材料", "300398", "2026-10-29T15:00:00", [], dims, [], manager=manager)
    return view, render_markdown(view)


def _real_producer_dims(calendar, risk_alerts):
    from src.agent.deep_research.orchestrator import _qualitative_evidence_pack
    from src.deep_research_dims.scenarios_dim import build_scenarios_dim
    from src.schemas.deep_research_dims import DIM_IDS, DIM_MODELS, EventPlan
    from src.schemas.report_schema import Intelligence

    dims = {key: DIM_MODELS[key]() for key in DIM_IDS}
    dims["intel"] = dims["intel"].model_copy(update={
        "event_calendar": [EventPlan(event=event, date=date, outcomes=[], plans=[]) for event, date in calendar],
        "intelligence": Intelligence(risk_alerts=risk_alerts),
    })
    pack = _qualitative_evidence_pack(dims)
    assert pack.get("catalysts"), "真实 producer 从日历生成催化"
    dims["scenarios"] = build_scenarios_dim(_ctx(), 20.0, pack, None)
    assert dims["scenarios"].status == "ok" and dims["scenarios"].valuation_basis == "none"
    return dims


@pytest.mark.parametrize("position", ["first-line", "after-newline", "inline-between-facts"])
def test_manager_copy_of_catalyst_block_consolidated_with_boundaries_kept(position: str) -> None:
    """经理世界观逐字复制 builder 的完整催化块：在首行、换行之后或 builder 的句间位置都
    与事件表同源消重；行内嵌在两句事实之间时保留原块句界，两侧事实不粘连。块外的研究
    文句、换行与日期口径逐字保留。"""
    dims = _real_producer_dims([("年度业绩预告", "2027-01-31")], ["上游原料价格波动"])
    block = f"后续观察/催化：{'；'.join(dims['scenarios'].scenarios.catalysts)}。"
    unique_before, unique_after = "前一笔订单仍待核验", "后一笔订单已验收。"
    worldview = {
        "first-line": f"{block}\n{unique_after}\n末行独有说明。",
        "after-newline": f"{unique_before}。\n{block}\n{unique_after}",
        "inline-between-facts": f"{unique_before} {block}{unique_after}",
    }[position]
    view, markdown = _manager_worldview_report(dims, worldview)
    trend = markdown.split("## 三、走势", 1)[1].split("## 四、", 1)[0]
    assert "后续观察/催化" not in trend, "整块同源催化只在事件表"
    assert markdown.count("2027-01-31") == 1
    narrative = view["scenarios_narrative"]
    if position == "inline-between-facts":
        assert f"{unique_before}。{unique_after}" in narrative, "行内复述去掉后保留原块句界"
    elif position == "after-newline":
        assert f"{unique_before}。\n\n{unique_after}" in narrative, "块外两句与换行逐字保留"
    else:
        assert narrative.startswith(unique_after), "首行块去掉后从下一条独有句开始"
    assert "末行独有说明。" not in worldview or "末行独有说明。" in narrative


def test_manager_single_calendar_catalyst_restated_only_dropped_when_same_source() -> None:
    """经理稿单独逐字复述一个完整「事件（日期）」句：与事件行已展示的信息完全同源时只留
    事件表；日期不同（同名不同时间）或带独有判断的句子保留。"""
    dims = _real_producer_dims([("年度业绩预告", "2027-01-31"), ("限售股解禁", "未知(按A股规则")], [])
    worldview = (
        "年度业绩预告（2027-01-31）。年度业绩预告（2027-02-15）。"
        "年度报告披露（2027-01-31）尚需结合原件复核。限售股解禁（未知(按A股规则）。独有判断：冷链认证待处理。"
    )
    view, markdown = _manager_worldview_report(dims, worldview)
    narrative = view["scenarios_narrative"]
    assert "年度业绩预告（2027-01-31）。" not in narrative, "同源事件日期只留事件表"
    assert markdown.count("年度业绩预告（2027-01-31）") == 0
    assert "年度业绩预告（2027-02-15）。" in narrative, "同名不同时间保留"
    assert "年度报告披露（2027-01-31）尚需结合原件复核。" in narrative, "含独有判断的句子保留"
    assert "限售股解禁（未知(按A股规则）。" in narrative, "事件行会截掉日期正文的句子保留"
    assert "独有判断：冷链认证待处理。" in narrative


def test_risk_restatement_kept_unless_whole_alert_quoted_standalone() -> None:
    """风险只在完整同源时归位消息面：经理稿完整逐字、独立成句的整条警报（多句警报整条
    连续出现）去掉；单个片段、与警报同字面但分属不同事实的句子不能证明同源，保留；
    builder 风险段里只去掉与警报精确相同的整条，多句的独立结构化条目整体保留。"""
    from src.schemas.deep_research_dims import DIM_IDS, DIM_MODELS
    from src.schemas.report_schema import Intelligence
    from src.schemas.value_scenarios import ValueScenarios

    alert = "客户集中度走高。现金流承压"
    structured = "资金面观察：大宗交易折价收窄。有两项证据。第二句仍属同一条目"
    dims = {key: DIM_MODELS[key]() for key in DIM_IDS}
    dims["intel"] = dims["intel"].model_copy(update={
        "intelligence": Intelligence(risk_alerts=[alert, "恢复时间暂不明确"]),
    })
    dims["scenarios"] = dims["scenarios"].model_copy(update={
        "status": "ok", "valuation_basis": "none",
        "scenarios": ValueScenarios(risks=[alert, structured, "恢复时间暂不明确"]),
        "narrative": f"主要风险/反证：{alert}；{structured}；恢复时间暂不明确。",
    })
    unique = "独有经理判断：冷链认证仍等正式处理，并须与客户出具的质量证明逐项对照。"
    other_fact = "欧洲维修产线进度落后于计划，恢复时间暂不明确。"
    cases = {
        "whole": (alert + "。", False),
        "fragment": ("现金流承压。", True),
        "same-words-other-fact": (other_fact, True),
    }
    for name, (quote, kept) in cases.items():
        view, markdown = _manager_worldview_report(dims, unique + quote)
        trend = markdown.split("## 三、走势", 1)[1].split("## 四、", 1)[0]
        assert unique in trend and structured in trend, name
        if name == "whole":
            assert markdown.count("现金流承压") == 1 and markdown.count("客户集中度走高") == 1, "整条警报只在消息面一份"
        elif name == "fragment":
            assert "现金流承压。" in trend, "单个片段不能证明同源，保留"
        else:
            assert other_fact in trend, "同字面不同事实保留"
    # builder 风险段：只去掉与警报精确相同的整条；多句结构化条目整体保留
    view, markdown = _manager_worldview_report(dims, unique)
    trend = markdown.split("## 三、走势", 1)[1].split("## 四、", 1)[0]
    assert "客户集中度走高" not in trend and "现金流承压" not in trend
    assert structured in trend and "恢复时间暂不明确" not in trend
    assert "恢复时间暂不明确" in markdown, "警报原文仍在消息面"


def test_structured_risk_block_stays_atomic_in_trend_merge() -> None:
    """情景回退里按原始条目重建的 builder 块（催化块、风险段）作为原子单位参与走势合并：
    风险段里多句的原始条目（如资金面观察）不会被经理稿里恰好同字面的句子拆掉；经理稿
    逐字复制整段情景回退时块只保留一份；两类独有内容都在。"""
    from src.agent.deep_research.orchestrator import _qualitative_evidence_pack
    from src.deep_research_dims.scenarios_dim import build_scenarios_dim
    from src.schemas.deep_research_dims import DIM_IDS, DIM_MODELS
    from src.schemas.report_schema import Intelligence

    evidence = "项目风险已有两项明确证据。海外交付延迟。北区应收周转延长。"
    dims = {key: DIM_MODELS[key]() for key in DIM_IDS}
    dims["capital"] = dims["capital"].model_copy(update={"narrative": evidence})
    dims["intel"] = dims["intel"].model_copy(update={
        "event_calendar": [],
        "intelligence": Intelligence(risk_alerts=["关税披露原件尚未提供"]),
    })
    pack = _qualitative_evidence_pack(dims)
    assert any(evidence in risk for risk in pack["risks"]), "真实 producer 把资金面观察整条放进风险段"
    dims["scenarios"] = build_scenarios_dim(_ctx(), 20.0, pack, None)
    assert dims["scenarios"].status == "ok" and dims["scenarios"].valuation_basis == "none"
    # 与消息面警报精确相同的首条已归位消息面；资金面观察整条（含内部两句）留在风险段
    structured = "资金面观察：" + evidence
    projected_block = "主要风险/反证：" + structured + "。"

    # 经理稿另述欧洲供应商、恰好用了同一句「海外交付延迟。」：结构化条目与经理句都保留
    unique = "独有经理判断：冷链认证仍等正式处理，并须与客户出具的质量证明逐项对照。"
    manager_text = unique + "欧洲供应商方面需单独核对。海外交付延迟。"
    view, _ = _manager_worldview_report(dims, manager_text)
    assert manager_text in view["scenarios_narrative"] and "关税披露原件尚未提供" not in view["scenarios_narrative"]
    assert view["scenarios_narrative"].startswith(manager_text), "块原样接在自由正文之后"
    assert view["scenarios_narrative"].endswith(projected_block), "风险段整块原样一份，内部两句未被拆掉"
    # 经理稿逐字复制整段情景回退：块只保留一份
    view, _ = _manager_worldview_report(dims, dims["scenarios"].narrative + unique)
    assert view["scenarios_narrative"].count(structured) == 1 and unique in view["scenarios_narrative"]


@pytest.mark.parametrize("alert", ["上游原料价格波动", "上游原料价格波动。", "上游原料价格波动。"])
def test_alert_punctuation_variants_consolidate_whole_entry_without_empty_labels(alert: str) -> None:
    """警报末尾带句号（或整条警报以句号收尾）时与风险段条目仍按同一比较键归位：整条从块里
    去掉、块内其余条目完整、不生成空标签，也不会因标点差异漏摘而被分句拆开。"""
    from src.schemas.deep_research_dims import DIM_IDS, DIM_MODELS
    from src.schemas.report_schema import Intelligence
    from src.schemas.value_scenarios import ValueScenarios

    independent = "独立风险措辞：原料价格上行；交付周期拉长"
    dims = {key: DIM_MODELS[key]() for key in DIM_IDS}
    dims["intel"] = dims["intel"].model_copy(update={"intelligence": Intelligence(risk_alerts=[alert])})
    dims["scenarios"] = dims["scenarios"].model_copy(update={
        "status": "ok", "valuation_basis": "none",
        "scenarios": ValueScenarios(risks=["上游原料价格波动", independent], catalysts=[]),
        "narrative": f"主要风险/反证：上游原料价格波动；{independent}。",
    })
    view, markdown = _manager_worldview_report(dims, "独有经理判断：冷链认证仍等正式处理，并须与客户出具的质量证明逐项对照。")
    narrative = view["scenarios_narrative"]
    assert narrative.endswith(f"主要风险/反证：{independent}。"), "块内其余条目完整，无空标签"
    assert markdown.count("上游原料价格波动") == 1 and "主要风险/反证：。" not in narrative
    # 风险段全部同源时不留空标签
    dims["scenarios"] = dims["scenarios"].model_copy(update={
        "scenarios": ValueScenarios(risks=["上游原料价格波动"], catalysts=[]),
        "narrative": "主要风险/反证：上游原料价格波动。",
    })
    view, markdown = _manager_worldview_report(dims, "独有经理判断：冷链认证仍等正式处理，并须与客户出具的质量证明逐项对照。")
    assert "主要风险/反证" not in view["scenarios_narrative"] and markdown.count("上游原料价格波动") == 1


def test_free_quotes_keep_question_modality_and_parenthetical_attribution() -> None:
    """同字面的逐字事实须同用途、同语气才归位：「事件（日期）？」问句、多句警报里任一句换成
    问号、带归属的括注引用（「旧核验草案中标注（…）」）都保留，不留空括注；经理对来源
    主因的问句不顶掉情景回退里的权威陈述。"""
    from src.deep_research_dims.scenarios_dim import catalyst_segment

    unique = "独有经理判断：冷链认证仍等正式处理，并须与客户出具的质量证明逐项对照。"
    dims = _real_producer_dims([("年度业绩预告", "2027-01-31")], ["国内订单未达到年报披露目标。恢复时间暂不明确"])
    block = catalyst_segment(dims["scenarios"].scenarios.catalysts)
    reason = "Choice 在截至 2026-10-29 的近180日窗口无可追溯机构目标价"  # 该构建链的权威来源陈述
    cases = {
        "dated question": unique + "年度业绩预告（2027-01-31）？公司仍未确认该时间。",
        "attribution in parentheses": f"旧核验草案中标注（{block}）但日期尚未经公司确认。{unique}",
        "interior question of multi-sentence alert": unique + "国内订单未达到年报披露目标？恢复时间暂不明确。",
        "manager question about provider reason": unique + reason + "？请以来源最新公告为准。",
    }
    for name, worldview in cases.items():
        view, markdown = _manager_worldview_report(dims, worldview)
        narrative = view["scenarios_narrative"]
        assert worldview in narrative, (name, narrative)
        assert "（。）" not in narrative and "（）" not in narrative, name
        if name == "manager question about provider reason":
            assert reason + "。" in narrative, "权威来源陈述不被经理问句顶掉"
    # 对照：同字面的陈述句仍归位各自唯一出口
    view, markdown = _manager_worldview_report(dims, unique + "年度业绩预告（2027-01-31）。")
    assert "年度业绩预告（2027-01-31）。" not in view["scenarios_narrative"]
    view, markdown = _manager_worldview_report(dims, unique + "国内订单未达到年报披露目标。恢复时间暂不明确。")
    assert "国内订单未达到年报披露目标" not in view["scenarios_narrative"]


def test_raw_risk_entry_with_trailing_space_is_rebuilt_whole() -> None:
    """资金面叙事按 160 字裁切、条目末尾留空白时：风险段按已采纳条目原文还原整块（去空白
    只用于和警报比较的键）——与消息面精确相同的整条归位、多句条目整体保留且只一份。"""
    from src.agent.deep_research.orchestrator import _qualitative_evidence_pack
    from src.deep_research_dims.scenarios_dim import build_scenarios_dim
    from src.schemas.deep_research_dims import DIM_IDS, DIM_MODELS
    from src.schemas.report_schema import Intelligence

    alert = "关税披露原件尚未提供"
    notes = "项目风险已有两项明确证据。海外交付延迟。北区应收周转延长。"
    clip = notes + ("核对上游报价及公开交付单。" * 20)[:159 - len(notes)] + " "
    assert len(clip) == 160 and clip.endswith(" ")
    dims = {key: DIM_MODELS[key]() for key in DIM_IDS}
    dims["capital"] = dims["capital"].model_copy(update={"narrative": clip + "这段超出展示上限"})
    dims["intel"] = dims["intel"].model_copy(update={
        "event_calendar": [], "intelligence": Intelligence(risk_alerts=[alert]),
    })
    pack = _qualitative_evidence_pack(dims)
    dims["scenarios"] = build_scenarios_dim(_ctx(), 20.0, pack, None)
    assert any(risk.endswith(" ") for risk in dims["scenarios"].scenarios.risks), "真实 producer 的条目带末尾空白"
    unique = "独有经理判断：冷链认证仍等正式处理，并须与客户出具的质量证明逐项对照。"
    view, markdown = _manager_worldview_report(dims, unique + "欧洲项目须单独核验。海外交付延迟。")
    assert markdown.count(alert) == 1, "同源整条只在消息面一份"
    assert notes in view["scenarios_narrative"] and "欧洲项目须单独核验。海外交付延迟。" in view["scenarios_narrative"]
    assert view["scenarios_narrative"].count(notes) == 1, "多句条目整体保留且只一份"


@pytest.mark.parametrize("opening, closing", [("“", "”"), ("「", "」")])
def test_attributed_quotations_survive_single_outlet_cleanup(opening: str, closing: str) -> None:
    """带归属的引文（“…”/「…」）是独有材料：经理稿与终读里括在引号内的催化块、范围句，以及
    跨句引文里的多句警报与事件日期都原样保留，引号内不会被删空；引号外独立重复的范围句
    仍只留模板一处；旧稿里引用的来源句不顶掉当前的权威来源陈述。"""
    from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE, catalyst_segment

    dims = _real_producer_dims([("年度业绩预告", "2027-01-31")], ["国内订单未达到年报披露目标。恢复时间暂不明确"])
    block = catalyst_segment(dims["scenarios"].scenarios.catalysts)
    quoted_block = f"旧核验草案中标注{opening}{block}{closing}但日期尚未经公司确认。"
    quoted_scope = f"供应商旧方案曾写道{opening}{NON_VALUATION_SCOPE}{closing}新版本口径待核验。"
    meridian = "北区返工记录仍需核对正式原件。"
    view, markdown = _manager_worldview_report(dims, quoted_block + quoted_scope + NON_VALUATION_SCOPE + meridian)
    narrative = view["scenarios_narrative"]
    assert quoted_block in narrative and quoted_scope in narrative and meridian in narrative
    # 引文里带归属的一份保留；引号外独立重复的范围句去掉；醒目提示框只有模板一处
    assert narrative.count(NON_VALUATION_SCOPE) == 1
    assert markdown.count(NON_VALUATION_SCOPE) == 2 and markdown.count("> ⚠️ **范围说明**：") == 1

    final_quote = f"上次的旧方案曾写道{opening}旧设备另行核验。{NON_VALUATION_SCOPE}{closing}新版本仍待核验。"
    final = _final_read_from_model(
        (dims["scenarios"], dims["conclusion"], dims["signal"]), final_quote + NON_VALUATION_SCOPE + meridian
    )
    view, _ = _render_report(dims["scenarios"], dims["conclusion"], dims["signal"], final_conclusion=final)
    assert final_quote in view["final_note"] and meridian in view["final_note"]
    assert view["final_note"].count(NON_VALUATION_SCOPE) == 1, "终读里引号外的独立重复范围句仍去掉"

    for phrase in ("国内订单未达到年报披露目标。恢复时间暂不明确", "年度业绩预告（2027-01-31）"):
        worldview = f"旧核验草案记录：{opening}欧洲项目须单独核验。{phrase}。该草案尚未正式发布。{closing}"
        view, _ = _manager_worldview_report(dims, worldview)
        assert worldview in view["scenarios_narrative"], "跨句引文里的多句警报与事件日期保留"

    reason = "Choice 在截至 2026-10-29 的近180日窗口无可追溯机构目标价。"
    worldview = f"旧核验草案记录：{opening}欧洲项目须单独核验。{reason}该草案尚未正式发布。{closing}"
    view, _ = _manager_worldview_report(dims, worldview)
    assert worldview in view["scenarios_narrative"] and view["scenarios_narrative"].count(reason) == 2


def test_final_read_keeps_attributed_history_after_trade_guard() -> None:
    """终读引文先过原句守卫、再按归属保留：旧草案引文里的历史评分是被引用的证据，不被
    展示层的评分陈述剥除；引文内紧邻的交易动作照常被守卫去掉，其后的固定范围句原样保留
    （范围说明仍只在模板提示框一处）；引号外的普通报告文本照常走展示清理，raw 终读不变。"""
    from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE

    scenarios, conclusion, signal = _conclusion_signal_chain()
    outside = "本次维持独立评估。"
    cases = {
        "attributed historical score": ("总评分为48分。", "总评分为48分。"),
        "guard removes adjacent action": ("建议退出，" + NON_VALUATION_SCOPE, NON_VALUATION_SCOPE),
    }
    for name, (middle, needed) in cases.items():
        response = "旧评估草案记载：“海外订单仍待核验。" + middle + "正式公告次日补发。”" + outside
        final = _final_read_from_model((scenarios, conclusion, signal), response)
        view, markdown = _render_report(scenarios, conclusion, signal, final_conclusion=final)
        assert needed + "正式公告次日补发。”" in view["final_note"], name
        assert "建议退出" not in view["final_note"] and outside in view["final_note"], name
        assert view["final_conclusion"] == response
        assert markdown.count("> ⚠️ **范围说明**：") == 1

    # 经理稿与终读各有一段开头相同的旧来源引文、内部事实不同：两段都原样保留，
    # 同一开头不让一方顶掉另一方，独有事实不会被改写成缺少来源引号的本次判断
    from unittest.mock import patch

    from src.deep_research_dims.manager_writeup import generate_manager_writeup
    from src.deep_research_dims.render import build_view
    from src.schemas.deep_research_dims import DIM_IDS, DIM_MODELS

    dims = {key: DIM_MODELS[key]() for key in DIM_IDS}
    dims.update(scenarios=scenarios, conclusion=conclusion, signal=signal)
    stem = "旧方案曾写道“欧洲设备须另行核验。"
    manager_quote = stem + "北区当年的保养合同尚待公司确认。”"
    final_quote = stem + "新产线的验收签字须另行对照。”"

    def call_wave(adapter, system, facts, *, wave):
        return {"section_narratives": {"investment": manager_quote}} if wave == "wave_b_main_sections" else {}

    with patch("src.deep_research_dims.manager_writeup._call_wave", call_wave):
        manager = generate_manager_writeup(object(), "飞凯材料", "300398", dims, [])
    final = _final_read_from_model((scenarios, conclusion, signal), final_quote)
    view = build_view(
        "飞凯材料", "300398", "2026-10-29T15:00:00", [], dims, [], manager=manager, final_conclusion=final
    )
    assert manager_quote in view["investment_narrative"] and final_quote in view["final_note"]
    # 引号之后的独立完整句照常去重
    repeated = final_quote + "北美订单仍待逐笔核验。北美订单仍待逐笔核验。"
    final = _final_read_from_model((scenarios, conclusion, signal), repeated)
    view = build_view("飞凯材料", "300398", "2026-10-29T15:00:00", [], dims, [], final_conclusion=final)
    assert final_quote in view["final_note"] and view["final_note"].count("北美订单仍待逐笔核验。") == 1


@pytest.mark.parametrize(
    "raw, expected_quote, phrase, count",
    [
        pytest.param(
            "旧评估草案记载：“海外订单仍待核验。”北美订单待核验。北美订单待核验。后续继续核验。",
            "旧评估草案记载：“海外订单仍待核验。”", "北美订单待核验。", 1, id="duplicate-after-quote"),
        pytest.param(
            "旧评估草案记载：“海外订单仍待核验。”{scope}后续继续核验。",
            "旧评估草案记载：“海外订单仍待核验。”", "{scope}", 0, id="current-scope-after-quote"),
        pytest.param(
            "总评分为47.39分，旧评估草案记载：“海外订单仍待核验。正式公告次日补发。”后续继续核验。",
            "旧评估草案记载：“海外订单仍待核验。正式公告次日补发。”", "总评分为47.39分", 0,
            id="outside-score-before-quote"),
        pytest.param(
            "观察与条件跟踪，旧评估草案记载：“海外订单仍待核验。正式公告次日补发。”后续继续核验。",
            "旧评估草案记载：“海外订单仍待核验。正式公告次日补发。”", "观察与条件跟踪", 0,
            id="outside-stance-before-quote"),
        pytest.param(
            "旧评估草案记载：“海外订单仍待核验。建议退出”。后续继续核验。",
            "旧评估草案记载：“海外订单仍待核验。”", "建议退出", 0, id="guarded-action-keeps-closing-quote"),
        pytest.param(
            "旧评估草案记载：“海外订单仍待核验。”立即买入300股。后续继续核验。",
            "旧评估草案记载：“海外订单仍待核验。”", "立即买入", 0, id="current-action-after-quote"),
        # 第三十轮：引文首句的指令、引号内留空白后的指令、引号后带空白的当前评分
        pytest.param(
            "旧草案记载：“立即买入300股。合同仍待确认。”后续继续核验。",
            "旧草案记载：“合同仍待确认。”", "立即买入", 0, id="first-quote-sentence-guarded"),
        pytest.param(
            "旧草案记载：“合同仍待确认。 ”立即买入300股。后续继续核验。",
            "旧草案记载：“合同仍待确认。”", "立即买入", 0, id="action-after-quote-with-inner-space"),
        pytest.param(
            "旧草案记载：“合同仍待确认”， 总评分为47.39分。后续继续核验。",
            "旧草案记载：“合同仍待确认”", "总评分为47.39分", 0, id="current-score-after-quote-with-space"),
        pytest.param(
            "旧草案记载：“{scope}另有一条历史限制。”后续继续核验。",
            "旧草案记载：“{scope}另有一条历史限制。”", "{scope}", 1, id="quote-starting-with-scope-sentence"),
        pytest.param(
            "旧草案记载：“海外订单待核验，建议退出”，当前订单尚未验收。后续继续核验。",
            "旧草案记载：“海外订单待核验”", "建议退出", 0, id="guarded-action-keeps-current-fact-outside"),
    ],
)
def test_quote_marks_separate_cited_evidence_from_current_report_text(raw, expected_quote, phrase, count):
    """配对引号是独立的展示标记：先按整段已配对引文划分引文与正文，引文内容去掉外层引号后
    仍逐句过原守卫（不是豁免），只对引号外的普通正文做评分、范围句与同句展示清理——引号外
    的当前评分、综合动作陈述与范围句照常清理，引号后另起的独立句照常去重；配对引号作为
    展示结构原样输出，守卫删掉动作后本次结论不会被并入旧引文。"""
    from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE

    scenarios, conclusion, signal = _conclusion_signal_chain()
    raw, expected_quote, phrase = (item.format(scope=NON_VALUATION_SCOPE) for item in (raw, expected_quote, phrase))
    final = _final_read_from_model((scenarios, conclusion, signal), raw)
    view, markdown = _render_report(scenarios, conclusion, signal, final_conclusion=final)
    note = view["final_note"]
    assert expected_quote in note and note.count(phrase) == count and "后续继续核验。" in note, note
    assert view["final_conclusion"] == raw, "raw 终读不变"
    assert markdown.count("> ⚠️ **范围说明**：") == 1


@pytest.mark.parametrize(
    "raw, expected",
    [
        pytest.param(
            "旧草案记载：“经营证据仍待核验，总评分为48分，海外订单仍待核验。公告补发。”后续继续核验。",
            "旧草案记载：“经营证据仍待核验，总评分为48分，海外订单仍待核验。公告补发。”",
            id="opening-quote-closes-in-later-sentence"),
        pytest.param(
            "经理引述旧稿：“旧稿提到「年度指引」仍待公司确认。”后续独立句。",
            "经理引述旧稿：“旧稿提到「年度指引」仍待公司确认。”",
            id="nested-inner-quote-kept-once-with-outer"),
        pytest.param(
            "总评分为47分，旧草案记载：“经营证据仍待核验，总评分为48分。”后续继续核验。",
            "旧草案记载：“经营证据仍待核验，总评分为48分。”",
            id="outside-score-before-cross-sentence-quote"),
    ],
)
def test_carrier_quote_projected_from_whole_sentence(raw: str, expected: str) -> None:
    """承载句的引文区间按整句投影：左引号跨到后面的句子才闭合时，引文内部的逗号子句
    （含被引用的历史评分）仍按引文保留；嵌套的内层引号随外层整段保留一次；引号外的当前
    评分照常去掉。"""
    scenarios, conclusion, signal = _conclusion_signal_chain()
    final = _final_read_from_model((scenarios, conclusion, signal), raw)
    view, _ = _render_report(scenarios, conclusion, signal, final_conclusion=final)
    assert expected in view["final_note"], view["final_note"]
    assert "后续继续核验。" in view["final_note"] or "后续独立句。" in view["final_note"]
    assert "总评分为47分" not in view["final_note"] and view["final_conclusion"] == raw


@pytest.mark.parametrize(
    "candidate, retained, removed",
    [
        pytest.param(
            "旧草案记载：“旧稿写着「关注厂商订单，立即买入300股。」承包商仍未签字。”",
            ("旧稿写着「关注厂商订单", "」承包商仍未签字。"), ("立即买入",), id="nested-quote-guarded-recursively"),
        pytest.param(
            "旧草案记载：“「立即买入300股。」关注厂商订单。”",
            ("旧草案记载：“关注厂商订单。”",), ("立即买入", "「」"), id="emptied-inner-quote-leaves-no-shell"),
        pytest.param(
            "旧草案记载：“「立即买入300股」。汽车订单待合同复核。”",
            ("汽车订单待合同复核。",), ("立即买入300股", "「」"), id="emptied-inner-quote-drops-stray-period"),
        pytest.param(
            "旧草案记载：“立即买入300股。”", (), ("立即买入", "“”", "旧草案记载："), id="emptied-quote-drops-attribution"),
        pytest.param(
            "旧草案记载：“海外订单仍待核验”，当前订单尚未验收，立即买入300股。",
            ("“海外订单仍待核验”，当前订单尚未验收。",), ("立即买入",), id="original-separator-after-quote"),
        pytest.param(
            "旧稿称：“子公司称「合同待核验」。”若跌破20元，“立即退出”并清仓。",
            ("旧稿称：“子公司称「合同待核验」。”",), ("跌破20元", "立即退出", "并清仓"),
            id="punctuation-after-retained-nested-quote"),
        pytest.param(
            "总评分为47.39分。“旧合同尚未验收”。", ("“旧合同尚未验收”。",), ("总评分为47.39分",), id="ended-score-is-not-carrier"),
        pytest.param(
            "旧草案记载：“海外订单待核验”？", ("旧草案记载：“海外订单待核验”？",), (), id="question-mark-after-quote"),
        pytest.param(
            "若跌破20元，“立即退出”并清仓。", (), ("跌破20元", "立即退出", "并清仓"), id="inline-execution-quote-keeps-context"),
    ],
)
def test_final_read_paired_quotes_keep_attribution_and_guard_context(candidate, retained, removed):
    """第三十一轮：按整段已配对引文划分后——内层引文递归过守卫、清空的引文不留空壳与孤立
    出处词；右引号之后仍属于这句引文的原有句读跟随引文（问号、逗号、句号），引号外的当前
    评分与范围句照常清理，已结束的句子不算出处片段；行内纯执行引文不切断守卫原有的上下文
    （触发条件与承接动作一并去掉）。真实终读生成入口 → build_view → Markdown，raw 终读不变。"""
    followup = "后续继续核验。境外子公司的最新公告有待逐项核对原件。"
    raw = candidate + followup
    scenarios, conclusion, signal = _conclusion_signal_chain()
    final = _final_read_from_model((scenarios, conclusion, signal), raw)
    view, markdown = _render_report(scenarios, conclusion, signal, final_conclusion=final)
    note = view["final_note"]
    assert followup in note and note in markdown, note
    assert all(fragment in note for fragment in retained), note
    assert not any(fragment in note for fragment in removed), note
    assert view["final_conclusion"] == raw


def test_final_read_keeps_tail_prefix_embedded_in_prose() -> None:
    """终读里嵌在正文中的情景尾句前缀不是 builder 的完整样式：不删除，也不因此跨原句拼出
    动作；只有带 builder 实际句点的完整尾句才在展示层去掉。"""
    from src.deep_research_dims.scenarios_dim import QUALITATIVE_SCENARIOS_TAIL

    scenarios, conclusion, signal = _conclusion_signal_chain()
    response = "建议" + QUALITATIVE_SCENARIOS_TAIL[:-1] + "退出。订单仍需核验。"
    final = _final_read_from_model((scenarios, conclusion, signal), response)
    view, markdown = _render_report(scenarios, conclusion, signal, final_conclusion=final)
    assert "建议退出" not in markdown and "建议退出" not in view["final_note"]
    assert "订单仍需核验。" in view["final_note"] and view["final_conclusion"] == response
    complete = "建议" + QUALITATIVE_SCENARIOS_TAIL + "退出。订单仍需核验。"
    final = _final_read_from_model((scenarios, conclusion, signal), complete)
    view, _ = _render_report(scenarios, conclusion, signal, final_conclusion=final)
    assert "退出" not in view["final_note"] and "订单仍需核验。" in view["final_note"]
    assert view["final_note"].startswith("建议。"), "完整尾句去掉后只留独有前文"


@pytest.mark.parametrize("signal_status", ["degraded", "skipped"])
def test_scope_note_without_neutral_claim_when_signal_not_displayable(signal_status: str) -> None:
    """情景合法非估值而信号未完整完成/未选时：完整范围说明仍醒目一处，但不把未选或未完成的
    信号描述成中性（与首屏评级资格一致）；degraded 用真实构建链产生。"""
    from src.deep_research_dims.conclusion_dim import build_conclusion_dim
    from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE
    from src.deep_research_dims.signal_dim import build_signal_dim

    ctx = _ctx(_choice_target_research())
    scenarios = build_scenarios_dim(ctx, 20.0, _evidence_pack(), None)
    assert scenarios.status == "ok" and scenarios.valuation_basis == "none"
    if signal_status == "degraded":
        conclusion = build_conclusion_dim(ctx, {}, {}, scenarios.model_dump())
        assert conclusion.status == "degraded"
        signal = build_signal_dim(ctx, conclusion.model_dump(), scenarios.model_dump())
        assert signal.status == "degraded"
    else:
        _, conclusion, signal = _conclusion_signal_chain()
        signal = signal.model_copy(update={"status": "skipped"})
    _, markdown = _render_report(scenarios, conclusion, signal)
    assert markdown.count("未取得可追溯目标价") == 1
    assert "> ⚠️ **范围说明**：" + NON_VALUATION_SCOPE + "\n" in markdown, "范围说明保留完整限制且不带中性解释"
    assert "不代表看多或看空" not in markdown and "不表示看多或看空" not in markdown
    assert "评级：**" not in markdown, "无可发布信号时不渲染评级"
    assert "近180日窗口无可追溯机构目标价。" in markdown, "情景回退的独有来源理由保留"


@pytest.mark.parametrize(
    "research",
    [
        _choice_target_research(
            targets={"RATINGTARGETPRICE": 25.0, "RATINGTARGETPRICEMIN": 22.0, "RATINGTARGETPRICEMAX": 28.0}
        ),
        _choice_target_research(errors=["choice:targets:quota_exhausted"]),
    ],
    ids=["valuation", "degraded"],
)
def test_scope_dedupe_leaves_valuation_and_degraded_reports_untouched(research: Dict[str, Any]) -> None:
    """有效目标价的估值报告与目标价查询失败的降级报告不属非估值分支：没有范围说明，也不做剥离。"""
    scenarios, conclusion, signal = _conclusion_signal_chain(research)
    if research["errors"]:
        assert scenarios.status == "degraded"
    else:
        assert scenarios.valuation_basis == "analyst_consensus" and signal.status == "ok"
    _, markdown = _render_report(scenarios, conclusion, signal)
    assert "未取得可追溯目标价" not in markdown
    assert "范围说明" not in markdown and "非估值分析" not in markdown
    if not research["errors"]:
        assert signal.narrative in markdown, "估值信号叙事原样展示"


def test_chain_degraded_with_default_50_and_empty_dimensions() -> None:
    """R7 反例：显式 degraded 六维/贝叶斯、dimensions=[] 但默认 50/0.5 → 结论仍 degraded。"""
    from src.deep_research_dims.conclusion_dim import build_conclusion_dim
    from src.deep_research_dims.signal_dim import build_signal_dim

    scenarios = build_scenarios_dim(_ctx(), 20.0, _evidence_pack(), None)
    six_payload = {"framework": {"dimension_total": 50.0, "dimensions": []}, "status": "degraded"}
    bayes_payload = {"bayesian": {"prior_p": 0.5, "posterior_p": 0.5, "edge": 0.0}, "status": "degraded"}
    conclusion = build_conclusion_dim(_ctx(), six_payload, bayes_payload, scenarios.model_dump())
    assert conclusion.status == "degraded", conclusion.degraded_reason
    signal = build_signal_dim(_ctx(), conclusion.model_dump(), scenarios.model_dump())
    assert signal.status == "degraded"


def test_qualitative_content_required_for_conclusion() -> None:
    """仅 status/basis 两字段的裸 scenarios 不构成结论资格：需实质说明与条件/风险。"""
    from src.deep_research_dims.conclusion_dim import build_conclusion_dim

    bare = ScenariosDim(status="ok", valuation_basis="none").model_dump()
    conclusion = build_conclusion_dim(
        _ctx(),
        {"framework": {"dimension_total": 55.0, "dimensions": [{"dimension": "资金面"}]}},
        {"bayesian": {"posterior_p": 0.55}},
        bare,
    )
    assert conclusion.status == "degraded", conclusion.degraded_reason


# ---------------------------------------------------------------------------
# manager / 编排证据包（真实 Dim 模型）/ 渲染整链
# ---------------------------------------------------------------------------


def test_manager_section_keys_drop_ownership() -> None:
    from src.deep_research_dims.manager_writeup import DIM_SECTION_KEYS

    assert "ownership" not in DIM_SECTION_KEYS


def test_manager_evidence_complete_with_no_target_mode() -> None:
    """非估值三项 ok + 核心 ok 维度 → 经理终稿证据链完整（真实模型实例）。"""
    from src.deep_research_dims.manager_writeup import manager_evidence_complete
    from src.schemas.deep_research_dims import CapitalDim, FundamentalDim, SignalDim

    dims: Dict[str, Any] = {
        "fundamental": FundamentalDim(status="ok"),
        "capital": CapitalDim(status="ok", flow_summary="资金观察。"),
        "scenarios": ScenariosDim(status="ok", valuation_basis="none", narrative="非估值分析说明。"),
        "conclusion": _conclusion_dims_model("ok"),
        "signal": SignalDim(status="ok", one_sentence="观察。"),
    }
    assert manager_evidence_complete(dims)


def _conclusion_dims_model(status: str) -> Any:
    from src.deep_research_dims.conclusion_dim import build_conclusion_dim

    dimensions = [{"dimension": name, "score": 55.0, "indicators": [], "data_gaps": 0} for name in ("基本面", "情绪面", "资金面", "消息面", "技术面", "宏观")]
    return build_conclusion_dim(
        _ctx(),
        {"framework": {"dimension_total": 55.0, "dimensions": dimensions}},
        {"bayesian": {"prior_p": 0.5, "posterior_p": 0.55, "edge": 0.05}},
        ScenariosDim(
            status=status, valuation_basis="none", narrative="非估值分析说明。",
            scenarios={"catalysts": ["年报披露"], "risks": ["原料波动"]},
        ).model_dump() if status == "ok" else ScenariosDim(status=status, valuation_basis="none").model_dump(),
    )


def test_qualitative_evidence_pack_consumes_real_dim_models() -> None:
    """证据包消费真实 Dim 模型与 status：无可用研究时为空（scenarios 维持降级）。"""
    from src.agent.deep_research.orchestrator import _qualitative_evidence_pack
    from src.schemas.deep_research_dims import BusinessDim, IntelDim

    assert _qualitative_evidence_pack({}) == {}
    degraded_intel = IntelDim(status="degraded")
    assert _qualitative_evidence_pack({"intel": degraded_intel}) == {}
    # 核心 gate：fundamental/capital 未正常完成时非估值证据不充分
    from src.schemas.deep_research_dims import CapitalDim, FundamentalDim

    ok_intel = IntelDim(
        status="ok",
        root_cause={"event": "订单回暖", "mechanism": "下游补库", "magnitude": "正面利好", "persistence": "中期"},
    )
    assert _qualitative_evidence_pack({"intel": ok_intel}) == {}, "缺核心研究时证据包为空"
    core = {
        "fundamental": FundamentalDim(status="ok"),
        "capital": CapitalDim(status="ok", flow_summary="资金观察。"),
    }
    assert _qualitative_evidence_pack({**core, "intel": degraded_intel}) == {}
    assert _qualitative_evidence_pack({**core, "intel": ok_intel}).get("industry_space")
    # R7 反例：degraded intel 的残留根因载荷不得作为合格证据采纳
    degraded_with_payload = IntelDim(
        status="degraded",
        root_cause={"event": "旧根因", "mechanism": "旧机制", "magnitude": "正面利好", "persistence": "中期"},
    )
    assert _qualitative_evidence_pack({"intel": degraded_with_payload}) == {}
    intel = IntelDim(
        status="ok",
        root_cause={"event": "订单回暖", "mechanism": "下游补库", "magnitude": "正面利好", "persistence": "中期"},
    )
    business = BusinessDim(status="ok", narrative="成本曲线位于行业左侧。")
    pack = _qualitative_evidence_pack({**core, "intel": intel, "business": business})
    assert pack.get("industry_space") and pack.get("competitive_evolution")


class _DeterministicResearchAdapter:
    """既有 LLM 适配缝（call_with_tools/call_text → LLMResponse）上的确定性替身。

    零网络零付费：按真实提示词内容分派固定完成数据（业务/情报/资金研究 JSON、
    维度叙述、补充评分、终读结论、经理三波）；构建器/解析/评分/护栏/状态位全部
    走真实代码路径；未预期的 LLM 消费直接失败，防止静默旁路。
    """

    @staticmethod
    def _usage() -> Dict[str, int]:
        return {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}

    def _explore_content(self, user: str) -> str:
        if "业务画像" in user:
            return json.dumps(_BUSINESS_RESEARCH, ensure_ascii=False)
        if "情报收集" in user:
            return json.dumps(_INTEL_RESEARCH, ensure_ascii=False)
        if "资金" in user:
            return json.dumps(_CAPITAL_RESEARCH, ensure_ascii=False)
        raise AssertionError(f"未预期的探索研究消费: {user[:120]!r}")

    def _text_content(self, system: str) -> str:
        if "主笔基金经理" in system:
            if '"title_angle"' in system:
                return json.dumps(_MANAGER_WAVE_A, ensure_ascii=False)
            if '"thesis_points"' in system:
                return json.dumps(_MANAGER_WAVE_B, ensure_ascii=False)
            return json.dumps(_MANAGER_WAVE_C, ensure_ascii=False)
        if "投研评分员" in system:
            ids = re.findall(r"'([a-z_]+)'", system[system.rfind("["):])
            return json.dumps(
                {"indicators": [
                    {"id": ind, "score": 60, "basis_sentence": "依据输入事实给出的保守观察判断"}
                    for ind in ids
                ]},
                ensure_ascii=False,
            )
        if "分区叙述作者" in system:
            return "近期价格重心缓慢上移，波动区间收敛，成交温和，趋势口径以已披露日线数据为准。"
        if "中文投资结论" in system:
            return (
                "综合结论：行动保持观察与条件跟踪，不以高分或资金流入推升行动等级。"
                "基本面组件完整与主力资金近端流入是最关键论据，最大风险是上游原料成本上行。"
                "下一步关注年报披露与订单落地数据。"
            )
        raise AssertionError(f"未预期的文本消费: {system[:120]!r}")

    def call_with_tools(
        self, messages: List[Dict[str, Any]], tool_decls: List[Dict[str, Any]],
        timeout: Optional[float] = None,
    ) -> LLMResponse:
        user = "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "user")
        return LLMResponse(
            content=self._explore_content(user), provider="fixture", model="fixture",
            finish_reason="stop", usage=self._usage(),
        )

    def call_text(
        self, messages: List[Dict[str, Any]], *, provider: Optional[str] = None,
        temperature: Optional[float] = None, max_tokens: Optional[float] = None,
        timeout: Optional[float] = None,
    ) -> LLMResponse:
        system = str(next((m.get("content") or "") for m in messages if m.get("role") == "system"))
        return LLMResponse(
            content=self._text_content(system), provider="fixture", model="fixture",
            finish_reason="stop", usage=self._usage(),
        )


# 确定性研究完成数据（LLM 适配缝返回的固定完成内容；不含未取得的数字）。
_BUSINESS_RESEARCH = {
    "business_model": "深耕光通信涂覆材料的配方与工艺一体化生产商",
    "main_products": "光纤涂覆材料与显影剂等电子化学品，覆盖光通信与半导体两条线",
    "competitive_position": "国内光纤涂覆材料主要供应商之一，与进口品牌正面竞争",
    "vs_market_leader": "中端市场具备成本与服务响应优势（inferred，依据为公开行业资料）",
    "data_gaps": ["分产品收入结构未披露"],
    "narrative": "公司在中端市场地位稳固，成本曲线位于行业左侧，产品线向半导体材料延伸。",
}
_INTEL_RESEARCH = {
    "sentiment_summary": "公司公告与行业新闻中性偏正面",
    "earnings_outlook": "订单回暖但成本压力仍在",
    "risk_alerts": ["上游原料价格波动", "客户集中度较高"],
    "positive_catalysts": ["下游补库周期", "新产品验证进展"],
    "latest_news": "公司披露订单回暖公告",
    "unverified_count": 1,
    "evidence_items": [
        {"evidence": "订单回暖公告（news）", "strength": "weak_positive", "lr": 1.3, "date": "2026-10-20"}
    ],
    "root_cause": {
        "event": "材料订单回暖", "mechanism": "下游补库带动出货",
        "magnitude": "正面利好", "persistence": "中期",
    },
    "event_calendar": [
        {
            "event": "年报披露", "date": "2027-04",
            "outcomes": ["超预期", "符合预期"],
            "plans": ["跟踪披露的订单与出货数据", "对照原料披露价格复核毛利"],
        }
    ],
}
_CAPITAL_RESEARCH = {
    "flow_score": 70,
    "narrative": "主力资金近端持续净流入，与消息面订单回暖的根因一致；单源数据未独立核验。",
}
# 经理三波固定完成内容（非估值口径：无胜率猜值、无目标价、无交易动作词）。
_MANAGER_WAVE_A = {
    "title_angle": "无目标价下的资金观察",
    "executive_summary": (
        "本研究在未取得可追溯目标价的口径下完成：基本面组件完整，主力资金近端持续流入，"
        "消息面根因为订单回暖。结论为观察与条件跟踪，不以高分或资金流入推升行动等级，"
        "估值区间全部留空。后续验证条件见各维度与作战计划。"
    ),
    "section_titles": {
        "investment": "行动保持观察的依据",
        "market": "订单回暖驱动的盘面结构",
        "worldview": "补库周期的三种走向",
        "valuation": "估值锚从哪里来",
        "business": "业务画像与竞争地位",
        "intel": "消息面详析",
        "capital": "资金面分析",
        "technical": "技术面分析",
        "sentiment": "情绪面分析",
        "us_china": "中美竞争分析",
    },
    "dim_verdicts": {
        "基本面": "财务组件完整，健康度中等",
        "消息面": "订单回暖且风险可列举",
        "资金面": "主力资金近端持续流入",
        "情绪面": "机构观点未取得，如实披露",
        "技术面": "未纳入本轮研究",
        "宏观": "未纳入本轮研究",
    },
}
_MANAGER_WAVE_B = {
    "section_narratives": {
        "investment": "研究在无目标价口径下完成，行动保持观察与条件跟踪。六维与贝叶斯结果仅作观察条件引用，不推升行动等级。后续以订单落地与资金连续性作为主要验证事实。",
        "market": "盘面结构由订单回暖驱动，机制为下游补库带动出货。资金近端流入与消息面根因一致。量级与持续性以已披露口径为准。",
        "worldview": "第一种走向是订单持续落地带动出货上行；第二种是补库结束后回归平稳；第三种是原料成本上行压缩利润。三种走向均以已披露数据验证。",
        "valuation": "本报告未取得可追溯目标价，采用非估值分析：不给目标价、预期收益或估值驱动结论；估值相关区间全部留空。",
    },
    "thesis_points": [
        {"header": "无目标价的观察研究", "body": "本研究在未取得可追溯目标价的口径下完成，估值区间留空，行动保持观察与条件跟踪，不以高分推升行动等级，验证条件见作战计划。"},
        {"header": "资金近端持续流入", "body": "资金面显示主力资金近端持续流入，与消息面订单回暖的根因一致；连续性以已披露口径为准，单源数据未独立核验。"},
        {"header": "验证条件已经明确", "body": "后续以订单落地、成本走势与资金连续性为验证事实；任何走向切换都以已披露数据为准，不依赖假设推演。"},
    ],
    "risk_matrix": [
        {"risk": "上游原料价格波动", "impact": "成本上行压缩毛利", "trigger": "原料披露价格高于已披露区间"},
        {"risk": "客户集中度较高", "impact": "单一大客户波动放大业绩弹性", "trigger": "披露的客户结构出现变化"},
    ],
    "money_paths": [
        {"name": "财报验证驱动", "win_rate": "不提供", "playbook": "以披露的订单落地与成本数据验证判断，操作条件只引用规则作战计划。"}
    ],
    "scenario_triggers": {
        "optimistic": "订单持续落地且原料成本稳定",
        "neutral": "补库平稳、出货平稳",
        "pessimistic": "原料成本上行压缩利润",
    },
}
_MANAGER_WAVE_C = {
    "section_narratives": {
        "business": "公司产品线覆盖光通信与半导体两条线，中端市场地位稳固。与海外品牌相比具备成本与响应优势，分产品收入结构未披露，待定期报告补齐。",
        "intel": "消息面根因为订单回暖，机制是下游补库；风险集中在原料价格与客户集中度。年报披露为下一验证节点。",
        "capital": "主力资金近端持续净流入，窗口截至已披露交易日。单源数据未独立核验，连续性以后续披露为准。",
    },
}

# 垂直链维度子集（含核心 fundamental/capital 与真实业务/情报研究；其余当前维度
# 按 skipped 语义占位。完整 18 项付费验收归 root 后续，本测试只覆盖 B5 契约）。
_NO_TARGET_RESEARCH_DIMS = sorted({
    "phase", "history", "data", "fundamental", "capital", "intel", "business",
    "sector", "six_dim", "bayesian", "scenarios", "conclusion", "plan", "signal",
})


def _no_target_vertical_env(
    tmp_path, monkeypatch: pytest.MonkeyPatch, choice_transport: Any,
) -> Any:
    """非估值垂直链公共环境（多页装配只做一次；正例/负例/T-1 变体共用）。

    装配双轨引擎 + 确定性研究替身（零网络零真实模型）+ SQLite/报告目录隔离
    + 真实阶段0（基本面/资金/目标价经真实 manager 与 Choice 传输缝取得）+
    确定性日线缝 + 目标价成功空覆盖传输缝（三个 RATINGTARGETPRICE 原生值置
    None，其余合格财务/资金原生值原样保留）+ API SSE 受理可用。

    返回 (service, database, app, no_target_transport)；database 由调用方
    ``_engine.dispose()`` 收尾。
    """
    from fastapi import FastAPI
    from src.config import Config
    from src.storage import DatabaseManager
    from src.services import deep_research_service as service_module
    from api.v1.endpoints.deep_research import router

    cfg = choice_transport
    cfg.deep_research_engine = "dual_track"
    cfg.deep_research_timeout_seconds = 60
    cfg.enable_ifind_mcp = False
    monkeypatch.setattr(Config, "_instance", cfg)
    # API generate/stream 受理边界需要 agent 可用（无凭据环境的测试缝，
    # 与 test_issue64_scope_compat 同一口径）。
    monkeypatch.setattr(Config, "is_agent_available", lambda self: True)
    monkeypatch.setattr(service_module, "_get_dual_track_adapter", lambda: _DeterministicResearchAdapter())
    monkeypatch.setattr(service_module, "_DEEP_RESEARCH_DIR", tmp_path)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    database = DatabaseManager(f"sqlite:///{tmp_path / 'reports.sqlite'}")
    monkeypatch.setattr(service_module, "get_db", lambda: database)

    from src.agent.deep_research import orchestrator
    from src.deep_research_dims.context import _safe_fundamental

    today = date.today().isoformat()

    def _build_context(*args: Any, **kwargs: Any) -> SharedContext:
        # 真实阶段0：基本面/资金/目标价经真实 manager 与 Choice 传输缝取得
        # （force_refresh 令 24h 财务快照每次真实重取）；行情/日线用确定性夹具
        # （与既有执行测试同一缝）。
        ctx = SharedContext("300398", "飞凯材料", f"{today}T15:00:00", quote={"price": 20.0})
        ctx.history = [
            {"date": f"2026-09-{day:02d}", "open": 10, "high": 11, "low": 9, "close": 10.0 + day * 0.05, "volume": 1000}
            for day in range(1, 29)
        ]
        ctx.fundamental = _safe_fundamental("300398", ctx)
        return ctx

    monkeypatch.setattr(orchestrator, "build_shared_context", _build_context)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")

    # 公共历史传输缝（six_dim 周线过滤的既有有界补取，DB 优先同签名）提供
    # 确定性日线，替代 efinance 回退出站。
    import pandas as pd
    from src.services import history_loader

    def _deterministic_history(
        stock_code: str, days: int = 60, target_date: Any = None, min_records: Optional[int] = None,
    ) -> Any:
        rows = 1200
        idx = pd.bdate_range(end=today, periods=rows)
        return pd.DataFrame({
            "date": idx.strftime("%Y-%m-%d"),
            "open": [10.0] * rows,
            "high": [11.0] * rows,
            "low": [9.0] * rows,
            "close": [10.0 + i * 0.01 for i in range(rows)],
            "volume": [1000] * rows,
        }), "fixture_db"

    monkeypatch.setattr(history_loader, "load_history_df", _deterministic_history)

    # Choice 目标价缝（正例）：查询成功、契约有效但窗口无覆盖——仅把三个
    # RATINGTARGETPRICE 原生值置 None，其余合格财务/资金原生值原样保留。
    from data_provider.choice_adapter import ChoiceAdapter

    base_transport = ChoiceAdapter._native_request

    def no_target_transport(method: str, args: Any, options: Any, deadline: Any) -> Dict[str, Any]:
        raw = cast(Dict[str, Any], base_transport(method, args, options, deadline))
        if method == "css" and isinstance(raw.get("data"), dict):
            indicators = raw.get("indicators") or []
            for field in ("RATINGTARGETPRICE", "RATINGTARGETPRICEMIN", "RATINGTARGETPRICEMAX"):
                if field in indicators:
                    for values in raw["data"].values():
                        values[indicators.index(field)] = None
        return raw

    monkeypatch.setattr(ChoiceAdapter, "_native_request", staticmethod(no_target_transport))
    app = FastAPI()
    app.include_router(router)
    return service_module.deep_research_service, database, app, no_target_transport


def _sse_events(response: Any) -> List[Dict[str, Any]]:
    """解析 SSE 响应全文为事件列表（自然 EOF 后 client.post 才返回）。"""
    return [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]


def _assert_single_done_terminal(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """自然完成契约：accepted 起步、全程同一 run 身份、恰好一个 done 终态、
    无 error、EOF 前最后一个事件即 done。"""
    assert events, "SSE 流为空（未自然结束）"
    assert events[0]["type"] == "accepted"
    run_id = events[0]["run_id"]
    assert run_id, "accepted 事件必须携带 run 身份"
    assert all(event.get("run_id") == run_id for event in events), "全程同一 run 身份"
    terminals = [event for event in events if event["type"] in {"done", "error"}]
    assert len(terminals) == 1 and terminals[0]["type"] == "done", \
        f"自然单终态（无 error/重复 done）: {[e['type'] for e in events]}"
    done = terminals[0]
    assert done["run_id"] == run_id
    assert events[-1]["type"] == "done", "终态是流的最后一个事件（EOF 自然收尾）"
    return done


def test_no_target_real_orchestration_service_vertical(
    tmp_path, monkeypatch: pytest.MonkeyPatch, choice_transport: Any,
) -> None:
    """B5 验收证据（真实垂直链，仅外部边界受控，零网络零真实模型）。

    正例：Choice 目标价查询成功、契约有效且返回无覆盖（三个 RATINGTARGETPRICE
    字段为 None），业务/情报研究经真实 agent 循环+Pydantic 解析完成，基本面/资金
    经真实 manager 资格链完成，情景/结论/信号经真实构建+护栏+经理三波+渲染完成；
    服务落盘 markdown/子报告/dims.json/SQLite，API detail/download/dims 一致。
    断言 null 目标价/EV/价值区间、实际定性内容、醒目范围说明、观察/中性/低、
    三项不再仅因无覆盖进入 missing_layers、无胜率猜值。
    本版补充（PR #65 评审缺口2）：真实 API SSE 新鲜交付（自然 done/单终态/EOF、
    身份与落盘载荷一致）+ 缓存 SSE 同口径 + 真实惰性 PDF 导出文本断言
    （范围标记/定性内容不隐藏、无编造目标价/EV/收益/胜率）。
    负例：目标价查询真实失败（quota_exhausted）时三项 degraded，并在持久化
    结果中保持可见，不伪造完成。
    """
    from fastapi.testclient import TestClient

    service, database, app, no_target_transport = _no_target_vertical_env(
        tmp_path, monkeypatch, choice_transport,
    )
    try:
        with TestClient(app) as client:
            # —— 正例：经真实 API SSE 新鲜交付（缓存 SSE 不得替代新鲜交付）——
            stream = client.post(
                "/generate/stream",
                json={
                    "stock_code": "300398", "stock_name": "飞凯材料",
                    "dims": _NO_TARGET_RESEARCH_DIMS, "force_refresh": True,
                },
            )
            assert stream.status_code == 200, stream.text
            assert stream.headers["content-type"].startswith("text/event-stream")
            events = _sse_events(stream)
            done = _assert_single_done_terminal(events)
            run_id = events[0]["run_id"]
            assert stream.headers["x-research-run-id"] == run_id, "传输身份与受理身份一致"
            # done 载荷即正例结果（服务与 done 事件同一构造路径）
            result = done
            rid = result["report_id"]
            assert rid
            assert result["status"] == "success", (result["status"], result["error"])
            assert not {"scenarios", "conclusion", "signal"} & set(result["missing_layers"]), result["missing_layers"]
            dims = result["dimensions"]
            scenarios = dims["scenarios"]
            assert scenarios["status"] == "ok", scenarios["degraded_reason"]
            assert scenarios["valuation_basis"] == "none"
            assert scenarios["target_price"] is None and scenarios["expected_value"] is None
            assert scenarios["analyst_target"] is None
            assert scenarios["scenarios"]["scenarios"] == [], "无概率不创建结构化情景"
            assert scenarios["scenarios"]["horizons"] == {"horizon_1y": None, "horizon_3y": None, "horizon_5y": None}
            assert scenarios["scenarios"]["industry_space"], "证据包须来自真实完成的情报研究"
            assert scenarios["scenarios"]["competitive_evolution"]
            assert scenarios["scenarios"]["catalysts"] and scenarios["scenarios"]["risks"]
            conclusion = dims["conclusion"]
            assert conclusion["status"] == "ok", conclusion["degraded_reason"]
            assert conclusion["conclusion"]["action"] == "观察", "缺估值时行动保持观察/条件跟踪"
            assert conclusion["conclusion"]["value_range_1y"] is None
            assert conclusion["conclusion"]["value_range_5y"] is None
            signal = dims["signal"]
            assert signal["status"] == "ok", signal["degraded_reason"]
            assert signal["rating"] == "中性" and signal["confidence"] == "低"
            assert signal["signal_type"] == "非估值观察"
            assert signal["target_price"] is None and signal["expected_value"] is None
            assert dims["six_dim"]["framework"]["dimensions"], "评分真实执行并产生维度明细"
            bad_events = [e for e in result["guardrail_events"] if e["dim"] in {"scenarios", "conclusion", "signal"}]
            assert not bad_events, "非估值模式不得触发概率/锚点类护栏误报"

            markdown = result["markdown"]
            assert "非估值分析" in markdown and "未取得可追溯目标价" in markdown, "范围说明醒目"
            from src.deep_research_dims.scenarios_dim import NON_VALUATION_SCOPE

            assert markdown.count(NON_VALUATION_SCOPE) == 1, "同源固定范围句只出现一次（结论/走势回退不重复）"
            assert "股权架构与高管" not in markdown, "退役维度不得出现在新报告"
            assert "无目标价下的资金观察" in markdown, "经理波A标题真实渲染"
            assert "以订单落地与资金连续性作为主要验证事实" in markdown, "经理波B主干叙述不得隐藏"
            # issue #115 审查收敛：旧路径节并入事件跟踪，胜率列不再渲染
            # （贝叶斯「先验/后验/市场隐含胜率」为既有机器口径文案，不受影响）；
            # 老形态 playbook 保全为待定事项（负向验证路径未被丢弃），其中的规则提示
            # 条款由事件表尾注统一说明一次，不在行内重复
            assert "胜率 不提供" not in markdown, "路径胜率列不再渲染"
            assert "| 待定 | 财报验证驱动（路径跟踪事项） | — | 以披露的订单落地与成本数据验证判断。 |" in markdown
            assert "操作条件只引用规则作战计划" not in markdown
            assert markdown.count("事件核验/跟踪动作不含交易点位") == 1
            assert "约50%" not in markdown
            # issue #114 复审：终读行动声明句不直灌（行动唯一出口在结论/规则表），
            # 独有论据/风险/核验研究句保留进结论节。
            assert "综合结论：行动保持观察" not in markdown, "终读行动声明不直灌正文（复审；经理标题同字样不受影响）"
            assert "最关键论据" in markdown and "上游原料成本上行" in markdown, (
                "终读独有论据与风险句保留（复审：终读独有内容保留）"
            )
            assert "下一步关注年报披露与订单落地数据" in markdown, "终读核验句保留"
            assert result["final_conclusion"], "done 事件保留终读结构化字段"
            assert result["available_dim_reports"], "实际标记章节应落盘子报告"
            for dim in result["available_dim_reports"]:
                assert (tmp_path / f"{rid}_dim_{dim}.md").exists()

            # done 载荷与落盘事实一致（完整维度/护栏逐字段相等，不只看状态）
            data = client.get(f"/reports/{rid}").json()["data"]
            assert data["markdown"] == markdown
            assert data["dimensions"] == dims, "流式 done 与历史详情维度完全一致"
            assert data["guardrail_events"] == result["guardrail_events"]
            assert data["available_dim_reports"] == result["available_dim_reports"]
            assert data["run_id"] == run_id, "落盘载荷归属同一运行"
            download = client.get(f"/reports/{rid}/markdown")
            assert download.status_code == 200
            assert download.text == markdown
            dims_api = client.get(f"/reports/{rid}/dims")
            assert dims_api.status_code == 200
            dims_api_data = dims_api.json()["data"]
            assert dims_api_data["dimensions"] == dims, "维度产物与 done 完全一致"
            assert dims_api_data["guardrail_events"] == result["guardrail_events"]
            run_status = client.get(f"/runs/{run_id}")
            assert run_status.status_code == 200
            assert run_status.json()["status"] == "finished"
            assert run_status.json()["report_id"] == rid, "运行账本身份与终态一致"

            # —— 缓存 SSE 同口径（补充覆盖，不替代上面的新鲜交付）——
            cached = client.post(
                "/generate/stream",
                json={
                    "stock_code": "300398", "stock_name": "飞凯材料",
                    "dims": _NO_TARGET_RESEARCH_DIMS, "force_refresh": False,
                },
            )
            assert cached.status_code == 200, cached.text
            cached_done = _assert_single_done_terminal(_sse_events(cached))
            assert cached_done["cache_hit"] is True, "同日同子集经报告日缓存复用"
            assert cached_done["report_id"] == rid
            assert cached_done["markdown"] == markdown
            assert cached_done["dimensions"] == dims, "缓存 SSE 与新鲜交付同一维度口径"

            # —— 真实惰性 PDF 导出（不 mock 渲染器：WeasyPrint 真实渲染 + pypdf 提取）——
            listing = client.get("/reports")
            assert listing.status_code == 200
            assert next(i for i in listing.json()["data"] if i["id"] == rid)["has_pdf"] is False, \
                "PDF 惰性：未请求前报告无 PDF"
            pdf = client.get(f"/reports/{rid}/pdf")
            assert pdf.status_code == 200, pdf.text
            assert pdf.content[:5] == b"%PDF-", "真实渲染字节"
            assert pdf.headers["content-type"] == "application/pdf"
            listing2 = client.get("/reports")
            assert next(i for i in listing2.json()["data"] if i["id"] == rid)["has_pdf"] is True, \
                "惰性生成落库可见"
            import io

            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(pdf.content))
            pdf_text = "".join(page.extract_text() or "" for page in reader.pages)
            assert "未取得可追溯目标价" in pdf_text, "醒目范围说明进入 PDF"
            assert (
                re.sub(r"\s+", "", pdf_text).count("仅基于已完成研究给出定性情景与观察结论") == 1
            ), "同源固定范围句在 PDF 也只出现一次"
            assert "订单回暖" in pdf_text, "实际定性内容未在导出中隐藏"
            assert "无目标价下的资金观察" in pdf_text, "经理终稿标题在 PDF 保留"
            assert "最关键论据" in pdf_text, "终读独有研究句与 Markdown 同源进 PDF（复审）"
            assert "综合结论：行动保持观察" not in pdf_text, "终读行动声明不进 PDF（与 Markdown 同源一致）"
            assert "观察" in pdf_text and "中性" in pdf_text, "观察/中性口径一致"
            assert "约50%" not in pdf_text
            assert not re.search(r"目标价[：:]\s*\d", pdf_text), "PDF 不得出现编造目标价数值"
            # money-path 胜率列随路径节并入事件跟踪不再渲染；贝叶斯先验/后验
            # 胜率是既有机器口径（规格保留 总分→贝叶斯先验 链），数值原样保留、
            # 不受本禁令约束。老形态 playbook 保全为待定事项（PDF 表格提取会
            # 拆行，断言用路径名短词）。
            assert "财报验证驱动" in pdf_text, "路径 playbook 待定行保全进 PDF"
            assert not re.search(r"（胜率\s*(?:约)?[\d.]", pdf_text), "PDF 不得出现编造胜率估值"
            assert "后验胜率" in pdf_text, "既有贝叶斯量化数值不被全局禁令误伤"
            assert not re.search(r"预期收益空间[：:]?\s*[+-]?\d", pdf_text), "PDF 不得出现编造收益空间"

        # —— 负例：目标价查询真实失败 → 三项 degraded 且持久化可见 ——
        from data_provider.choice_adapter import ChoiceAdapter
        from data_provider.cross_source_validator import SourceReadError

        def targets_denied(method: str, args: Any, options: Any, deadline: Any) -> Dict[str, Any]:
            if method == "css" and "RATINGTARGETPRICE" in str(args[1]):
                raise SourceReadError("choice", "quota_exhausted")
            return no_target_transport(method, args, options, deadline)

        monkeypatch.setattr(ChoiceAdapter, "_native_request", staticmethod(targets_denied))
        negative = service.generate_report("300398", "飞凯材料", dims=_NO_TARGET_RESEARCH_DIMS, force_refresh=True)
        rid2 = negative["report_id"]
        assert rid2 and rid2 != rid
        assert {"scenarios", "conclusion", "signal"} <= set(negative["missing_layers"])
        assert negative["status"] == "partial"
        neg_dims = negative["dimensions"]
        assert neg_dims["scenarios"]["status"] == "degraded"
        assert "额度" in (neg_dims["scenarios"]["degraded_reason"] or "")
        assert neg_dims["conclusion"]["status"] == "degraded"
        assert neg_dims["signal"]["status"] == "degraded"
        neg_md = negative["markdown"]
        assert "调用额度受限" in neg_md, "真实失败原因渲染可见"
        # 首屏回退复用信号真实降级原因（估值依据不足）并说明评级/操作建议不可用
        assert "未提供综合评级或操作建议（估值依据不足" in neg_md, "证据链不完整说明可见"
        assert "评级：**" not in neg_md.split("## 一、结论")[0]
        assert "无目标价下的资金观察" not in neg_md, "证据链不完整时经理终稿不伪造"
        with TestClient(app) as client:
            data2 = client.get(f"/reports/{rid2}").json()["data"]
            assert data2["dimensions"]["scenarios"]["status"] == "degraded"
            assert {"scenarios", "conclusion", "signal"} <= set(data2["missing_layers"])
            dims_api2 = client.get(f"/reports/{rid2}/dims")
            assert dims_api2.status_code == 200
            assert dims_api2.json()["data"]["dimensions"]["signal"]["status"] == "degraded"
    finally:
        database._engine.dispose()


@pytest.mark.usefixtures("offline_egress_guard")
def test_render_no_target_report_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """渲染单测（非 B5 验收证据）：18 项契约 dims 夹具 + 非估值三项 ok →
    guardrail/经理证据链/渲染一致。真实编排+服务的验收证据见上方
    test_no_target_real_orchestration_service_vertical。"""
    # dims 夹具里的六维周线补取注入空样本（走既有"快照不足→保留共享快照"回退），
    # 避免渲染单测经趋势罗盘真实拉取行情。
    import pandas as pd

    monkeypatch.setattr(
        "src.services.history_loader.load_history_df",
        lambda stock_code, *, days, min_records: (pd.DataFrame(), "fixture"),
    )
    from datetime import datetime

    from src.deep_research_dims.guardrail import apply_guardrails
    from src.deep_research_dims.manager_writeup import (
        INCOMPLETE_EVIDENCE_NOTE,
        manager_evidence_complete,
    )
    from src.deep_research_dims.render import build_view, render_markdown, validate_structure

    dims = _full_dims_without_ownership()
    payloads = {d: m.model_dump() for d, m in dims.items()}
    events, adjusted = apply_guardrails(payloads)
    # 非估值模式不触发概率/锚点类误报
    assert not [e for e in events if e.dim in {"scenarios", "conclusion", "signal"}]
    from src.schemas.deep_research_dims import parse_dim

    dims = {key: parse_dim(key, value) for key, value in adjusted.items()}
    complete = manager_evidence_complete(dims)
    assert complete, "非估值三项 ok 后经理证据链完整"
    view = build_view(
        "飞凯材料", "300398", datetime.now().isoformat(timespec="seconds"),
        [], dims, events, report_id="300398_202610291500",
        final_conclusion="终读结论可用。" if complete else INCOMPLETE_EVIDENCE_NOTE,
        manager={},
    )
    markdown = render_markdown(view)
    assert "股权架构与高管" not in markdown, "退役维度不得出现在新报告"
    assert "非估值" in markdown, "范围说明必须醒目"
    # issue #114 复审：终读纯研究句（无评分/行动）保留在结论节；显式评分/
    # 建议行动句仍不直灌（唯一出口在六维表与综合评级/规则表）。
    assert "终读结论可用。" in markdown, "终读独有研究句进结论节（复审：终读独有内容保留）"
    assert view["final_conclusion"] == "终读结论可用。", "结构化载荷保留终读字段"
    assert validate_structure(markdown) == []


def _full_dims_without_ownership() -> Dict[str, Any]:
    """渲染夹具（非验收证据）：全部 18 项契约维度，非估值三项 ok，
    其余为最小 ok 实例/规则装配；仅覆盖模板与结构校验，不证明研究真实完成。"""
    from src.deep_research_dims.bayesian_dim import build_bayesian_dim
    from src.deep_research_dims.conclusion_dim import build_conclusion_dim
    from src.deep_research_dims.data_dim import build_data_dim
    from src.deep_research_dims.history_dim import build_history_dim
    from src.deep_research_dims.phase_dim import build_phase_dim
    from src.deep_research_dims.plan_dim import build_plan_dim
    from src.deep_research_dims.sector_dim import build_sector_dim
    from src.deep_research_dims.signal_dim import build_signal_dim
    from src.deep_research_dims.six_dim import build_six_dim
    from src.schemas.deep_research_dims import (
        BusinessDim,
        CapitalDim,
        FinancialDataQuality,
        FundamentalDim,
        IntelDim,
        SentimentDim,
        SupplyChainDim,
        TechnicalDim,
        UsChinaDim,
    )

    ctx = SharedContext(stock_code="300398", stock_name="飞凯材料", as_of="2026-10-29T15:00:00")
    ctx.quote = {"price": 20.0}
    ctx.history = [
        {"date": f"2026-09-{day:02d}", "open": 10, "high": 11, "low": 9, "close": 10.0 + day * 0.05, "volume": 1000}
        for day in range(1, 29)
    ]
    ctx.fundamental = {"pe_ttm": 40.0, "pb": 3.0, "research": _choice_target_research()}
    dims: Dict[str, Any] = {}
    dims["phase"] = build_phase_dim(ctx)
    dims["history"] = build_history_dim(ctx)
    # 财务维度用显式 ok 契约实例（本测试聚焦非估值三项与渲染一致性；
    # build_fundamental_dim 的字段资格链由 test_deep_research_dims 覆盖）。
    dims["fundamental"] = FundamentalDim(
        status="ok",
        data_quality=FinancialDataQuality(state="complete", obtained_count=6, rule_usable_count=6, health_components=5),
        health_score=62.0,
        narrative="财务组件完整评估：评分 62（参与 5/5 组件）。",
    )
    dims["data"] = build_data_dim(ctx)
    dims["sector"] = build_sector_dim(ctx)
    dims["six_dim"] = build_six_dim(ctx, dims["data"].model_dump(), None)
    dims["bayesian"] = build_bayesian_dim(dims["six_dim"].model_dump(), [])
    dims["scenarios"] = build_scenarios_dim(ctx, 20.0, _evidence_pack(), None)
    dims["conclusion"] = build_conclusion_dim(ctx, dims["six_dim"].model_dump(), dims["bayesian"].model_dump(), dims["scenarios"].model_dump())
    dims["plan"] = build_plan_dim(ctx, dims["data"].model_dump(), "观察")
    dims["signal"] = build_signal_dim(ctx, dims["conclusion"].model_dump(), dims["scenarios"].model_dump())

    dims["intel"] = IntelDim(status="ok", narrative="消息面观察。")
    dims["supply_chain"] = SupplyChainDim(status="ok", narrative="产业链观察。")
    dims["capital"] = CapitalDim(status="ok", flow_summary="资金观察。", narrative="资金面观察。")
    dims["technical"] = TechnicalDim(status="ok", narrative="技术面观察。")
    dims["sentiment"] = SentimentDim(status="ok", narrative="情绪面观察。")
    dims["us_china"] = UsChinaDim(status="ok", narrative="中美链观察。")
    dims["business"] = BusinessDim(status="ok", narrative="业务画像观察。")
    expected = {
        "signal", "data", "intel", "plan", "phase", "history", "six_dim", "bayesian",
        "conclusion", "supply_chain", "scenarios", "fundamental", "sector", "technical",
        "capital", "sentiment", "us_china", "business",
    }
    assert set(dims) == expected and "ownership" not in dims
    return dims


def test_interrupted_render_receives_stage0_adopted_quote_price():
    """真实 orchestrator 中断入口透传阶段 0 已采用行情价（issue #117 复审
    根因化的真实入口验证）：quote 空时首屏现价明确不可用、不以历史回退收盘
    计算参考价差。"""
    from src.agent.deep_research.orchestrator import _interrupted_result
    from src.deep_research_dims.context import SharedContext
    from src.schemas.deep_research_dims import DIM_MODELS

    ctx = SharedContext("300398", "飞凯材料", "2026-12-03T15:00:00")
    ctx.quote = {}  # 无有效实时行情（历史日线仍保留 27 根收盘）
    ctx.history = [
        {"date": f"2026-11-{day:02d}", "close": 20.0, "high": 20.4, "low": 19.6, "volume": 1000}
        for day in range(1, 28)
    ]
    from src.core.research_run import ResearchRun

    run = ResearchRun(3600.0, run_id="run-interrupt-test")
    run.context = ctx
    run.dimensions = {"business": DIM_MODELS["business"]()}  # ok 维度让部分报告可成文
    result = _interrupted_result(run, "300398", "飞凯材料", {"data", "scenarios", "signal"}, None)
    assert result.status == "partial" and result.markdown
    front = result.markdown.split("## 一、结论")[0]
    assert "现价：**" not in front
    assert "｜ 参考价差：" not in front


def test_final_read_quote_units_clear_execution_and_keep_facts() -> None:
    """终读引文单元的实际 producer 回归（R32 验收序列）：守卫在完整原句上识别指令——
    嵌套引文里的触发/祈使/承接动作整条清除，被清空的引文连同空外壳与冒号出处一起去掉；
    引文内的独立事实与原标点逐字节保留，普通事实不因紧挨开引号被吞，句读贴原边界收口；
    raw 终读字段与 Markdown 展示一致性不变。触发与并列连词的连接成分（「跌破20元，
    并清仓」）在无引文的原句上同样整条清除（共享守卫的连接成分）。"""
    scenarios, conclusion, signal = _conclusion_signal_chain()
    followup = "后续继续核验。后续还会逐项核对公司发布的验收文件与客户披露的合同明细。"
    cases = (
        ("旧稿记载：“若跌破20元，「立即退出」并清仓。合同尚未验收。”",
         ("旧稿记载：“合同尚未验收。”",), ("跌破20元", "立即退出", "并清仓")),
        ("旧稿记载：“若跌破20元，「并清仓」。”", (), ("跌破20元", "并清仓", "“”", "旧稿记载：")),
        ("若跌破20元，“立即退出（海外订单尚未验收）”并清仓。",
         ("海外订单尚未验收",), ("跌破20元", "立即退出", "并清仓")),
        ("若跌破20元，“立即退出，合同仍待确认”并清仓。",
         ("合同仍待确认",), ("跌破20元", "立即退出", "并清仓")),
        ("境内公司仍未验收“立即买入300股”，海外订单待验收。",
         ("境内公司仍未验收", "海外订单待验收。"), ("立即买入", "“”")),
        ("旧稿记载：“「立即买入300股」，”。", (), ("立即买入", "“，”", "旧稿记载：")),
        ("旧稿记载：“历史旧文称「海外订单待核验」？，仍需线下核对。”",
         ("「海外订单待核验」？", "仍需线下核对。"), ()),
        ("旧稿记载：“海外订单待核验” ？", ("“海外订单待核验”", "？"), ()),
        ("旧稿记载：“海外订单待核验”\n ，当前订单尚未验收，立即买入300股。",
         ("当前订单尚未验收。", "，"), ("立即买入",)),
        ("若跌破20元，并清仓。合同尚未验收。", ("合同尚未验收。",), ("跌破20元", "并清仓")),
    )
    for prefix, retained, removed in cases:
        raw = prefix + followup
        final = _final_read_from_model((scenarios, conclusion, signal), raw)
        view, markdown = _render_report(scenarios, conclusion, signal, final_conclusion=final)
        note = view["final_note"]
        assert view["final_conclusion"] == raw, "raw 终读字段（SSE/API 同源）不变"
        assert followup in note and note in markdown, (prefix, note)
        assert all(part in note for part in retained), (prefix, note)
        assert not any(part in note for part in removed), (prefix, note)
        assert not note.startswith(("，", ",", "。", "？")), (prefix, note)


def test_final_read_quote_operands_and_deep_citations_share_full_guard() -> None:
    """终读引文触发/动作与深层引文的实际 producer 回归（R33 验收序列）：引号字符在归一/
    压缩检测视图让位后，守卫在完整原句上识别同一语句——引号包住的触发（「若股价“跌破
    20元”并清仓」「“若跌破20元”，并清仓」「若跌破“20元”并清仓」「“若跌破20元”同时
    清仓」）整条清除且引文里的触发/价格字节不以孤引文残留；深层引文里的祈使清除后不留
    只剩句读的空外壳；出处引文以句末句读收尾时其后的独立事实保留、不重复句号。"""
    scenarios, conclusion, signal = _conclusion_signal_chain()
    followup = "合同尚未验收。后续还会逐项核对公司发布的验收文件与客户披露的合同明细。"
    cases = (
        ("若股价“跌破20元”并清仓。南区订单仍未验收。",
         ("南区订单仍未验收。",), ("跌破20元", "并清仓", "若股价")),
        ("“若跌破20元”，并清仓。", (), ("跌破20元", "并清仓")),
        ("若跌破“20元”并清仓。", (), ("20元", "并清仓")),
        ("旧稿记载：“若跌破20元”同时清仓。", (), ("跌破20元", "同时清仓", "旧稿记载：")),
        ("旧稿记载：“曾称「子公司提出“立即买入300股。”」随后公告另行核验。”本次维持独立评估。",
         ("随后公告另行核验。", "本次维持独立评估。"), ("立即买入", "“。”")),
        ("旧稿记载：“海外订单仍待核验。建议退出。 ”本次维持独立评估。",
         ("旧稿记载：“海外订单仍待核验。”", "本次维持独立评估。"), ("建议退出", "。”。")),
        ("旧稿记载：“海外订单仍待核验。建议退出。\n”本次维持独立评估。",
         ("旧稿记载：“海外订单仍待核验。”", "本次维持独立评估。"), ("建议退出", "。”。")),
    )
    for prefix, retained, removed in cases:
        raw = prefix + followup
        final = _final_read_from_model((scenarios, conclusion, signal), raw)
        view, markdown = _render_report(scenarios, conclusion, signal, final_conclusion=final)
        note = view["final_note"]
        assert view["final_conclusion"] == raw, "raw 终读字段（SSE/API 同源）不变"
        assert followup in note and note in markdown, (prefix, note)
        assert all(part in note for part in retained), (prefix, note)
        assert not any(part in note for part in removed), (prefix, note)


def test_final_read_quoted_facts_survive_and_connected_actions_clear() -> None:
    """终读引文内事实语境的实际 producer 回归（R34–R36 验收序列，精确整句比较）：引号里的
    第三方主体行为与评级引用是文献，逐字节保留（主体只拥有紧贴它的那个客观谓语子句，
    可带普通时态/时间与已知材料出处；紧邻评级语境、评级谓语或评级迁移的标签连同引文内
    标点），守卫未触及的引文连内部空白逐字保留（“？”标记）；同一引文里独立断开的语句、
    明示读者（投资者应）或条件触发的指令照常清除，引文里的独有事实保留；触发之后的并列
    连词后面再接价位/引导词的指令整条清除；整句被清除后不再重复一次收口。"""
    scenarios, conclusion, signal = _conclusion_signal_chain()
    followup = "南区订单仍未验收。研究员会逐项核对公司发布的验收文件与客户披露的合同明细。"
    facts = (
        "大股东“减持至4%”的公告已经披露。",
        "报告原文提到基金“卖出全部持仓”对应赎回压力。",
        "该机构曾给出“买入”评级，客户订单仍待查证。",
        "券商历史评级为“买入”，本报告仅核对历史记录。",
        "旧稿称：「外部机构给出“买入”评级」。",
        "外部机构披露“买入（评级）”。",
        "公司将旧表格里的“？”标记改为待核验。",
        "大股东已“减持至4%”，公司公告可核查。",
        "该基金去年“卖出全部持仓”，对应赎回压力。",
        "该基金去年曾“卖出全部持仓”，对应赎回压力。",
        "券商历史评级是“买入”，本报告仅核对历史记录。",
        "券商历史评级由“买入”降至“持有”，本报告仅核对历史记录。",
        "外部机构披露“买入、评级”，客户订单仍待查证。",
        "券商报告注明“买入——评级维持不变”，当前仅核对历史记录。",
        "基金“减仓至4%”属历史公告，订单仍待验收。",
        "公司将旧表格里的“ ？ ”标记改为待核验。",
        "券商历史评级从“买入”下调至“持有”，本报告仅核对历史记录。",
        "该基金在年报中“卖出全部持仓”，公司披露的赎回压力仍待核对。",
        "该基金“卖出全部持仓”，公司公告已经上传。",
        # 主体带历史语境时，引文里的谓语链经顺承连接词延续；评级迁移两端的标签都是评级引用
        "该基金去年曾“买入300股，随后卖出全部持仓”，该交易已记入年报。",
        "券商历史评级从“持有”上调为“买入”，本报告仅核对历史记录。",
        "券商去年将该公司评级下调至“卖出”，本次仅核验历史记录。",
    )
    actions = (
        "若跌破20元，并在20元清仓。",
        "若跌破20元，同时重新建仓。",
        "若跌破20元，并立即清仓。",
        "若股价“跌破20元”并重新清仓。",
        "“若跌破20元”，并立即清仓。",
    )
    mixed = (  # （原文, 守卫后保留的引文与出处）：主体只拥有紧贴它的客观谓语
        ("大股东“北美订单尚未验收。立即买入300股。”", "大股东“北美订单尚未验收。”"),
        ("基金“合同尚未验收，立即买入300股”。", "基金“合同尚未验收”。"),
        ("该基金去年曾“卖出全部持仓；若跌破20元，立即清仓。”公司公告已上传。",
         "该基金去年曾“卖出全部持仓。”公司公告已上传。"),
        ("旧稿称：“该基金去年曾「卖出全部持仓；若跌破20元，立即清仓。」随后另行核对。”",
         "旧稿称：“该基金去年曾「卖出全部持仓。」随后另行核对。”"),
        ("基金“减持至4%，若跌破20元并立即清仓”。", "基金“减持至4%”。"),
        # 明示读者与条件触发的指令永不归属：与主体的事实同处一句段、或隔着内层引号都清除；
        # 引文整条清除后宿主主体短语随之去掉，其后事实之前不留悬空的主体
        ("该基金“投资者应立即买入300股”，公司公告已经上传。", "公司公告已经上传。"),
        ("该基金“若跌破20元并立即清仓”。公司公告已经上传。", "公司公告已经上传。"),
        ("该基金去年曾“卖出全部持仓及投资者应立即买入300股”，公司公告已经上传。",
         "该基金去年曾“卖出全部持仓”，公司公告已经上传。"),
        ("该基金“合同尚未验收且投资者应立即买入300股”。该公司公告已上传。",
         "该基金“合同尚未验收”。该公司公告已上传。"),
        ("基金“减持至4%并且投资者应立即清仓”；公司公告已经上传。", "基金“减持至4%”；公司公告已经上传。"),
        ("该基金“若股价「跌破20元」并立即买入300股”。该公司公告已上传。", "该公司公告已上传。"),
        ("该基金“若跌破「20元」并立即买入300股”。该公司公告已上传。", "该公司公告已上传。"),
        ("该基金在年报中“投资者应立即买入300股”，公司公告已经上传。", "公司公告已经上传。"),
        # 共享命中的显式祈使头（持有指令的 lead 命名组、价位后的整段引导）整条清除并随
        # 宿主短语判死；整条清除的子引文随完整宿主短语一起判死，外层引文的独立材料与
        # 归因保留（不完整宿主的「某」普通前缀不吞）；迁移槽只豁免完整评级标签，指令
        # 操作数照常清除、「买入」按引用保留；客观第三方限定照常逐字保留
        ("该基金去年曾“核验基金解禁后投资者宜随后持有至年报”。公司公告已上传。",
         "公司公告已上传。"),
        ("该基金去年曾“核验基金解禁后建议持有至年报”。公司公告已上传。",
         "公司公告已上传。"),
        ("该基金去年曾“20元建议买入”。公司公告已上传。", "公司公告已上传。"),
        ("历史材料称：「该基金去年曾“投资者应立即买入300股”。公司公告已经上传。」",
         "历史材料称：「公司公告已经上传。」"),
        # 整条死亡的子引文随宿主短语判死先于外层存活评估：外层内容因此全死时外壳
        # 一并判死、不留空壳引文，出处片段随之去掉，引号外的独立事实保留
        ("历史材料称：「该基金去年曾“投资者应立即买入300股”。」公司公告已经上传。",
         "公司公告已经上传。"),
        ("历史材料称：「该基金去年曾“投资者应立即买入300股”。大股东已“投资者应立即清仓”。」公司公告已经上传。",
         "公司公告已经上传。"),
        # 完整评级标签经已知并列/转折连词独立续接的复合事实是研究证据，整句保留；
        # 连词后接独立执行动作时评级保留、动作清除；附属操作参数括注随动作去掉
        ("券商评级为“买入”且维持原目标价。", "券商评级为“买入”且维持原目标价。"),
        ("券商评级为买入且维持原目标价。", "券商评级为买入且维持原目标价。"),
        ("券商评级为“买入”但下调目标价。", "券商评级为“买入”但下调目标价。"),
        ("券商评级为“买入”，且维持原目标价。", "券商评级为“买入”，且维持原目标价。"),
        ("券商评级为“买入”且立即卖出。", "券商评级为“买入”。"),
        ("券商历史评级由“买入”调整为“卖出”（全部持仓，分两批），本报告仅核对历史记录。",
         "券商历史评级由“买入”调整为，本报告仅核对历史记录。"),
        # 动作后括注各段全是已知操作参数才随动作删；括注是封闭单元、内部句读不截断
        # 分段——参数段后跟独立事实的括注保留全部证据（剥外层括号）；评级槽尾经分隔
        # 标点或连接词衔接的连续已知操作参数附着在同一动作上，随动作删除（只到连续
        # 参数前缀），其后的独立事实与后续句子保留；采用判定看见括注内后段参数时
        # 槽不豁免、动作清除，整括注删除仍须全段都是参数
        ("建议立即清仓（全部持仓，北美订单尚未验收）。",
         "全部持仓，北美订单尚未验收。"),
        ("建议立即清仓（全部持仓。北美订单尚未验收）。公司公告已上传。",
         "全部持仓。北美订单尚未验收。公司公告已上传。"),
        ("建议立即清仓（全部持仓！北美订单尚未验收）。公司公告已上传。",
         "全部持仓！北美订单尚未验收。公司公告已上传。"),
        ("评级为“卖出”（北美订单尚未验收。全部持仓，分两批。）。公司公告已上传。",
         "评级为（北美订单尚未验收。全部持仓，分两批。）。公司公告已上传。"),
        ("评级为“卖出”，只按收盘价。公司公告已上传。", "评级为。公司公告已上传。"),
        ("评级为“卖出”并分两批。公司公告已上传。", "评级为。公司公告已上传。"),
        ("评级为“卖出”且只按收盘价。公司公告已上传。", "评级为。公司公告已上传。"),
        ("评级为“卖出”但只按收盘价。公司公告已上传。", "评级为。公司公告已上传。"),
        ("评级为“卖出”但是分两批。公司公告已上传。", "评级为。公司公告已上传。"),
        ("评级为“卖出”（全部持仓并分两批）。公司公告已上传。", "评级为。公司公告已上传。"),
        ("评级为“卖出”，全部持仓，分两批。公司公告已上传。", "评级为。公司公告已上传。"),
        ("建议立即卖出，只按收盘价且合同尚未验收。公司公告已上传。",
         "合同尚未验收。公司公告已上传。"),
        ("建议立即卖出，只按收盘价，分两批。公司公告已上传。", "公司公告已上传。"),
        ("券商评级为“买入”且立即卖出。公司公告已上传。", "券商评级为“买入”。公司公告已上传。"),
        # 真句界之后的文字是新语句：独立价格事实与完整评级引用各留原句
        ("券商评级为“买入”。20元，是去年四季度的高点。",
         "券商评级为“买入”。20元，是去年四季度的高点。"),
        ("某基金在年报中“投资者应立即买入300股”，公司公告已经上传。",
         "某基金在年报中，公司公告已经上传。"),
        ("券商历史评级由“买入”调整为“卖出全部持仓”，本报告仅核对历史记录。",
         "券商历史评级由“买入”调整为，本报告仅核对历史记录。"),
        ("基金“对方要求在18元追加条件，核验基金解禁后持有至年报”。公司公告已上传。",
         "基金“对方要求在18元追加条件，核验基金解禁后持有至年报”。公司公告已上传。"),
        # 主体没有历史语境时，谓语链不跨句读续接
        ("该基金“买入300股，随后卖出全部持仓”，公司公告已经上传。", "该基金“买入300股”，公司公告已经上传。"),
        # 同一引文首部明示投资者、中段独有事实、尾部另一指令：事实保留，两处指令清除
        ("该基金“投资者应立即买入300股。合同尚未验收。若跌破20元并立即清仓。”公司公告已上传。",
         "该基金“合同尚未验收。”公司公告已上传。"),
    )
    quoted = "旧稿称：“子公司称「合同待核验」。”"
    terminal = "旧稿称：“海外订单仍待核验，境外子公司的验收公告仍须逐项核对。”"
    for prefix, expected in (
        *((fact, fact + followup) for fact in facts),
        *((action, followup) for action in actions),
        *((prefix, kept + followup) for prefix, kept in mixed),
        (quoted + "若跌破20元，“立即退出”并清仓。", quoted + followup),
        (terminal + "若跌破20元，并在20元清仓。", terminal + followup),
    ):
        raw = prefix + followup
        final = _final_read_from_model((scenarios, conclusion, signal), raw)
        view, markdown = _render_report(scenarios, conclusion, signal, final_conclusion=final)
        assert view["final_conclusion"] == raw, "raw 终读字段（SSE/API 同源）不变"
        assert view["final_note"] == expected and expected in markdown, (prefix, view["final_note"])
    for prefix in ("参考券商评级后的操作是", "财务风险评分通过后行动为"):  # 不是评级谓语的标签引文
        raw = prefix + "“买入”。" + followup
        final = _final_read_from_model((scenarios, conclusion, signal), raw)
        view, _ = _render_report(scenarios, conclusion, signal, final_conclusion=final)
        assert "“买入”" not in view["final_note"] and followup in view["final_note"], (prefix, view["final_note"])


def test_real_orchestration_links_three_specialties_and_freezes_writeup_on_stop(
    tmp_path, monkeypatch: pytest.MonkeyPatch, choice_transport: Any,
) -> None:
    """真实生产编排的三专项自动顺序关联与停止冻结（#126 覆盖缺口）。

    覆盖边界：既有专项 E2E（``test_issue124/125_specialty_e2e``）把
    ``orchestrator._run_dual_track`` 换成合成 dims 替身并在替身内**自调**
    ``_link_specialty``——生产编排的联动调用点（终读/经理终稿完成 →
    ``adopt_interrupted_writeup`` 冻结 → ``_fund_specialty_admitted`` 准入 →
    fund→financial→sector 顺序联动 → 成文）不在被测路径，删掉该调用点那些
    用例仍绿。本用例走真实服务入口（``service.generate_report`` → 生产
    ``run_dual_track`` → 真实 ``_run_dual_track`` 全链 → 真实 SQLite/落盘），
    专项数据缝与专项 E2E 同款（fund 业务维度替身、财务三件替身 + 合法评分、
    板块合法载荷构造器——只 stub 实际外部 I/O），存档、联动与冻结渲染真实
    执行，不替换任何编排逻辑；HTTP/SSE 传输契约由既有专项集成负责。

    第二次生成在财务 I/O stub 里对**主动传入的 run** 真实 ``stop``：已完成的
    终读结论与经理终稿经 ``adopt_interrupted_writeup`` 保留进冻结（部分）报告，
    已关联的基本面链接如实呈现，财务/板块按「研究已停止」缺口如实呈现（#123）。
    """
    from tests.test_financial_analysis_module import FAKE_ANALYSIS
    from tests.test_sector_analysis_schemas import _valid_payload
    from tests.test_issue124_specialty_e2e import _BUSINESS_PAYLOAD
    from tests.test_issue125_specialty_e2e import _FA_RE, _FD_RE, _SA_RE

    from src.config import get_config
    from src.core.research_run import ResearchRun
    from src.deep_research_dims import context as context_mod
    from src.services import financial_analysis_service as financial_service
    from src.services import fundamentals_service as fundamentals_service
    from src.services import sector_analysis_service as sector_service

    service, database, _app, _transport = _no_target_vertical_env(
        tmp_path, monkeypatch, choice_transport,
    )
    import src.storage as storage_pkg

    monkeypatch.setattr(storage_pkg, "get_db", lambda: database)  # 服务别名已由 fixture 指向同一 DB

    for module, attr in ((fundamentals_service, "_REPORT_DIR"),
                         (financial_service, "_REPORT_DIR"),
                         (sector_service, "_REPORT_DIR")):
        monkeypatch.setattr(module, attr, tmp_path / attr.strip("_").lower())

    dispatch_log: list = []  # 实际派发段记录（真实调用时序，非模板行顺序）

    def _record_fund_dispatch(*args, **kwargs):
        dispatch_log.append("fund")
        return dict(_BUSINESS_PAYLOAD)

    monkeypatch.setattr(fundamentals_service, "_research_dim", _record_fund_dispatch)


    def _fake_score(series, fund, quarterly=None):
        from src.services.financial_analysis_service import _annual_source_expectation

        return {**FAKE_ANALYSIS, "data_contract": get_config().financial_cache_contract,
                "analysis_version": financial_service._ANALYSIS_VERSION,
                "annual_routing": _annual_source_expectation("600519"),
                "completeness": "complete", "gaps": []}

    monkeypatch.setattr(financial_service, "_score_dims", _fake_score)
    monkeypatch.setattr(context_mod, "_safe_fundamental",
                        lambda code, ctx, adopted_valuation=None: {})  # 财务专项聚合出站缝
    # 专项服务的共享上下文缝（与专项 E2E 同款零出站 ctx）：编排层 stage-0 由
    # 既有 env 的 ``orchestrator.build_shared_context`` 提供（真数据），二者
    # 是不同模块属性互不影响；专项内 SharedContext/聚合吃合成 ctx 零出站。
    from datetime import date as _date
    from types import SimpleNamespace as _NS

    specialty_ctx = _NS(stock_code="300398", fundamental={}, quote={"price": 50.0},
                        stock_name="飞凯材料", limitations=[],
                        as_of=f"{_date.today().isoformat()}T15:00:00", history=[])
    monkeypatch.setattr(context_mod, "build_shared_context",
                        lambda *args, **kwargs: specialty_ctx)
    annual_calls = {"n": 0}
    stop_on_second = {"active": False, "run": None}

    def _fake_annual(code):
        annual_calls["n"] += 1
        dispatch_log.append("financial")
        target = stop_on_second["run"]
        if stop_on_second["active"] and target is not None:
            target.stop("cancelled")  # 财务 I/O stub 内对主动传入的 run 真实停止
        return {"years": [], "listed_at": None}

    monkeypatch.setattr(financial_service, "_fetch_annual_series", _fake_annual)
    monkeypatch.setattr(financial_service, "_fetch_quarterly_current", lambda code, **k: None)

    def _record_sector_dispatch(code, name, *, budget):
        dispatch_log.append("sector")
        return _valid_payload()

    monkeypatch.setattr(sector_service, "compose_report", _record_sector_dispatch)

    # —— 完整请求：三个真实专项自动按顺序关联；四个未接外部输入的附加维度
    #    （sentiment/supply_chain/technical/us_china）降级 → 主稿 partial（不
    #    要求整体 success，也不为此加大批供应商替身）——
    result = service.generate_report(
        "300398", "飞凯材料", dims=None, force_refresh=True,
        run=ResearchRun(float(get_config().deep_research_timeout_seconds)),
    )
    rid = result["report_id"]
    assert rid
    assert result["status"] in ("partial", "success"), (result["status"], result.get("error"), result.get("missing_layers"))
    assert result.get("missing_layers"), "附加维度缺口可见"
    assert set(result["missing_layers"]) <= {"sentiment", "supply_chain", "technical", "us_china"}, result["missing_layers"]
    assert not result.get("stop_reason"), "完整请求无停止原因"
    markdown = result["markdown"]
    fd_links = _FD_RE.findall(markdown)
    fa_links = _FA_RE.findall(markdown)
    sa_links = _SA_RE.findall(markdown)
    assert len(fd_links) == 1 and len(fa_links) == 1 and len(sa_links) == 1, (
        fd_links, fa_links, sa_links, result.get("missing_layers"))
    # 实际派发顺序（stub 边界记录的真实调用时序）：fund → financial → sector
    assert dispatch_log == ["fund", "financial", "sector"], dispatch_log
    # 存档在库（真实 SQLite）
    assert database.get_fundamentals_report(fd_links[0]) is not None
    assert database.get_financial_analysis_report(fa_links[0]) is not None
    assert database.get_sector_analysis_report(sa_links[0]) is not None
    # 独立详情读取与生成产物一致（真实落盘；终读经 markdown 渲染持久化）
    detail = service.get_report(rid)
    assert detail["markdown"] == markdown
    assert result.get("final_conclusion"), "终读结构化字段在 done 载荷"

    # —— 部分报告：财务生成中真实停止，已完成的终稿保留进冻结报告 ——
    dispatch_log.clear()
    stop_on_second["active"] = True
    run2 = ResearchRun(float(get_config().deep_research_timeout_seconds))
    stop_on_second["run"] = run2
    result2 = service.generate_report(
        "300398", "飞凯材料", dims=None, force_refresh=True, run=run2,
    )
    assert result2["status"] == "partial", result2["status"]
    assert result2.get("end_reason") == "cancelled", result2.get("end_reason")
    md2 = result2["markdown"]
    assert "本次研究结束原因" in md2, "冻结报告如实呈现停止原因"
    assert _FD_RE.findall(md2), "已关联的基本面专项状态经快照保留"
    assert not _FA_RE.findall(md2) and not _SA_RE.findall(md2), "财务与板块均无链接"
    assert "研究已停止，财务专项未完成" in md2
    assert "研究已停止，板块专项未启动" in md2
    assert result2.get("final_conclusion"), "已完成的终读结论保留（已有终稿不因停止丢失）"
    assert "无目标价下的资金观察" in md2, "经理终稿（确定性 adapter 既有标记）经 adopt_interrupted_writeup 保留"
    # 实际派发顺序与计数：基本面真实派发、财务派发一次后停止（板块零派发）
    assert dispatch_log == ["fund", "financial"], dispatch_log
    detail2 = service.get_report(result2["report_id"])  # 已保存结果真实持久化
    assert detail2["markdown"] == md2
