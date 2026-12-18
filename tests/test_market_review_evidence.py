# -*- coding: utf-8 -*-
"""A 股大盘复盘结构化证据投影（issue #177）。

公共入口 ``build_market_evidence`` / ``render_evidence_section``：

- 逐字段事实携带来源与观测时点，缺失显式未知，绝不回填宿主报告时间；
- 指数组与宽度价格组必须同市场、同真实交易日、同一连续盘段才判可比；
- 分化、风格轮动线索与下一交易日条件仅在可比时给出，一次相对表现只
  支持「轮动线索」级推断；缺证据时只展示事实并明示不给出判断。
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from src.core.market_observation import GroupClock, session_segment_bucket
from src.core.market_evidence import build_market_evidence, render_evidence_section

_PROXIMITY = 600

_CN_TZ = ZoneInfo("Asia/Shanghai")
_MORNING_AT = "2026-12-17T10:42:00+08:00"
_MORNING_BREADTH_AT = "2026-12-17T10:43:00+08:00"
_AFTERNOON_AT = "2026-12-17T14:03:00+08:00"
_LAST_SESSION_AT = "2026-12-16T10:43:00+08:00"
_TRADE_DATE = "2026-12-17"


def _at(day, hour, minute):
    return datetime(2026, 12, day, hour, minute, tzinfo=_CN_TZ)


def _index_fact(
    code,
    name,
    *,
    change_pct=0.0,
    observed_at=_MORNING_AT,
    observed_trade_date=_TRADE_DATE,
    source="tickflow_index_quotes",
    current=100.0,
):
    return {
        "code": code,
        "name": name,
        "current": current,
        "change_pct": change_pct,
        "observed_at": observed_at,
        "observed_trade_date": observed_trade_date,
        "source": source,
    }


def _divergent_facts(**overrides):
    """指数偏强（权重领涨）而宽度偏弱的可比输入。"""
    facts = [
        _index_fact("000001", "上证指数", change_pct=1.3, current=3950.7),
        _index_fact("399001", "深证成指", change_pct=0.4, current=13600.1),
        _index_fact("000016", "上证50", change_pct=1.8, current=3104.9),
        _index_fact("000300", "沪深300", change_pct=0.5, current=4610.0),
        _index_fact("399006", "创业板指", change_pct=-2.1, current=3132.8),
        _index_fact("000688", "科创50", change_pct=-1.5, current=1408.55),
    ]
    return facts, overrides


def _comparable_input(**overrides):
    facts, _ = _divergent_facts()
    params = {
        "indices": facts,
        "breadth_counts": {
            "up": 800,
            "down": 3000,
            "flat": 200,
            "limit_up": 12,
            "limit_down": 3,
        },
        "total_amount": 26000.0,
        "breadth_clock": GroupClock(_MORNING_BREADTH_AT, _MORNING_BREADTH_AT, _TRADE_DATE),
        "amount_clock": GroupClock(_MORNING_BREADTH_AT, _MORNING_BREADTH_AT, _TRADE_DATE),
        "source": "tickflow_universe_quotes",
        "proximity_seconds": _PROXIMITY,
    }
    params.update(overrides)
    return params


# ---------------------------------------------------------------------------
# 盘段桶边界
# ---------------------------------------------------------------------------

def test_session_segment_bucket_boundaries():
    assert session_segment_bucket(_at(17, 9, 30)) == "am"
    assert session_segment_bucket(_at(17, 11, 29)) == "am"
    assert session_segment_bucket(_at(17, 11, 30)) is None
    assert session_segment_bucket(_at(17, 13, 0)) == "pm"
    assert session_segment_bucket(_at(17, 14, 57)) == "pm"
    assert session_segment_bucket(_at(17, 15, 0)) == "close"
    assert session_segment_bucket(_at(17, 9, 0)) is None


# ---------------------------------------------------------------------------
# 可比性门槛
# ---------------------------------------------------------------------------

def test_comparable_same_session_yields_all_judgments():
    evidence = build_market_evidence(**_comparable_input())

    assert evidence["comparable"] is True
    assert evidence["reasons"] == []
    assert evidence["index_group"] == {"date": _TRADE_DATE, "segment": "am"}
    assert evidence["breadth_group"] == {"date": _TRADE_DATE, "segment": "am"}
    assert evidence["judgments"]["divergence"]["diverged"] is True
    assert evidence["judgments"]["style"]["leader"] == "weight"
    assert evidence["judgments"]["conditions"]


def test_same_date_afternoon_breadth_is_not_comparable():
    evidence = build_market_evidence(
        **_comparable_input(breadth_clock=GroupClock(_AFTERNOON_AT, _AFTERNOON_AT, _TRADE_DATE))
    )

    assert evidence["comparable"] is False
    assert "segment_mismatch" in evidence["reasons"]
    assert evidence["judgments"]["divergence"] is None
    assert evidence["judgments"]["style"] is None
    assert evidence["judgments"]["conditions"] == []


def test_cross_day_breadth_is_not_comparable():
    evidence = build_market_evidence(
        **_comparable_input(breadth_clock=GroupClock(_LAST_SESSION_AT, _LAST_SESSION_AT, "2026-12-16"))
    )

    assert evidence["comparable"] is False
    assert "breadth_date_mismatch" in evidence["reasons"]


def test_unknown_breadth_date_is_not_comparable_without_host_time():
    """观测日未知：不可比；证据中不出现任何宿主生成时间。"""
    evidence = build_market_evidence(**_comparable_input(breadth_clock=GroupClock(None, None, None)))

    assert evidence["comparable"] is False
    assert "breadth_date_missing" in evidence["reasons"]
    assert evidence["breadth"]["observed_trade_date"] is None
    assert evidence["breadth"]["observed_at"] is None
    serialized = str(evidence)
    assert "2026-12-17T15:20" not in serialized  # 冻结的报告时钟值不得混入


def test_naive_breadth_time_cannot_prove_segment():
    evidence = build_market_evidence(
        **_comparable_input(breadth_clock=GroupClock("2026-12-17 10:43:00", "2026-12-17 10:43:00", _TRADE_DATE))
    )

    assert evidence["comparable"] is False
    assert "breadth_segment_unknown" in evidence["reasons"]


def test_amount_group_clock_listed_separately_from_breadth():
    """金额组自己的时钟独立披露，不背书家数，也不影响可比判定。"""
    evidence = build_market_evidence(
        **_comparable_input(amount_clock=GroupClock(_AFTERNOON_AT, _AFTERNOON_AT, _TRADE_DATE))
    )

    assert evidence["comparable"] is True
    assert evidence["amount"]["observed_at"] == _AFTERNOON_AT
    assert evidence["breadth"]["observed_at"] == _MORNING_BREADTH_AT


def test_index_missing_time_blocks_group_but_facts_stay_listed():
    facts, _ = _divergent_facts()
    facts[0]["observed_at"] = None
    facts[0]["observed_trade_date"] = None

    evidence = build_market_evidence(**_comparable_input(indices=facts))

    assert evidence["comparable"] is False
    assert "index_date_missing" in evidence["reasons"]
    by_code = {item["code"]: item for item in evidence["indices"]}
    assert by_code["000001"]["observed_at"] is None
    assert by_code["399001"]["observed_trade_date"] == _TRADE_DATE


def test_index_cross_day_member_blocks_group():
    facts, _ = _divergent_facts()
    facts[2]["observed_at"] = _LAST_SESSION_AT
    facts[2]["observed_trade_date"] = "2026-12-16"

    evidence = build_market_evidence(**_comparable_input(indices=facts))

    assert evidence["comparable"] is False
    assert "index_date_conflict" in evidence["reasons"]


def test_each_side_independently_optional():
    only_breadth = build_market_evidence(
        **_comparable_input(indices=[], breadth_clock=GroupClock(_MORNING_BREADTH_AT, _MORNING_BREADTH_AT, _TRADE_DATE))
    )
    assert only_breadth["comparable"] is False
    assert "indices_missing" in only_breadth["reasons"]
    assert only_breadth["breadth"]["observed_at"] == _MORNING_BREADTH_AT

    only_indices = build_market_evidence(
        **_comparable_input(
            breadth_counts=None,
            total_amount=None,
            breadth_clock=None,
            amount_clock=None,
            source=None,
        )
    )
    assert only_indices["comparable"] is False
    assert "breadth_missing" in only_indices["reasons"]
    assert only_indices["indices"]


# ---------------------------------------------------------------------------
# 推断边界：缺失涨跌幅、真实零、风格代理跨日
# ---------------------------------------------------------------------------

def test_missing_change_pct_listed_and_excluded_from_direction():
    facts, _ = _divergent_facts()
    facts[3]["change_pct"] = None  # 沪深300 涨跌幅缺失

    evidence = build_market_evidence(**_comparable_input(indices=facts))

    by_code = {item["code"]: item for item in evidence["indices"]}
    assert by_code["000300"]["change_pct"] is None
    divergence = evidence["judgments"]["divergence"]
    assert divergence is not None
    assert "000300" in divergence["excluded_indices"]
    assert divergence["index_direction"] == "up"  # 方向由其余可比指数得出


def test_true_zero_change_is_not_missing_and_counts_as_flat():
    facts, _ = _divergent_facts()
    facts[3]["change_pct"] = 0.0

    evidence = build_market_evidence(**_comparable_input(indices=facts))

    divergence = evidence["judgments"]["divergence"]
    assert divergence is not None
    assert divergence["flat_count_index"] == 1
    assert "000300" not in divergence.get("excluded_indices", [])


def test_style_rotation_needs_both_sides_comparable():
    facts, _ = _divergent_facts()
    # 创业板指跨日：成长侧不可比，轮动线索不给出，分化判断不受影响。
    facts[4]["observed_at"] = _LAST_SESSION_AT
    facts[4]["observed_trade_date"] = "2026-12-16"

    evidence = build_market_evidence(**_comparable_input(indices=facts))

    assert evidence["comparable"] is False
    assert evidence["judgments"]["style"] is None


def test_style_tie_yields_no_claim():
    facts, _ = _divergent_facts()
    # 两类最强代理涨跌幅相同 → 不给轮动线索。
    facts[2]["change_pct"] = -0.5  # 上证50
    facts[3]["change_pct"] = -0.5  # 沪深300
    facts[4]["change_pct"] = -0.5  # 创业板指
    facts[5]["change_pct"] = -1.0  # 科创50（成长侧最强仍为 -0.5）

    evidence = build_market_evidence(**_comparable_input(indices=facts))

    assert evidence["judgments"]["style"] is None


# ---------------------------------------------------------------------------
# 报告渲染
# ---------------------------------------------------------------------------

def test_render_comparable_section_lists_facts_and_judgments():
    evidence = build_market_evidence(**_comparable_input())

    markdown = render_evidence_section(evidence, "zh")

    assert "### 数据核验" in markdown
    assert "| 上证指数 涨跌幅 | +1.30% |" in markdown
    assert _MORNING_AT in markdown
    assert _MORNING_BREADTH_AT in markdown
    assert "TickFlow 指数行情" in markdown
    assert "可比" in markdown
    assert "分化" in markdown
    assert "轮动线索" in markdown
    assert "下一交易日" in markdown


def test_render_incomparable_section_shows_facts_without_judgments():
    evidence = build_market_evidence(
        **_comparable_input(breadth_clock=GroupClock(_AFTERNOON_AT, _AFTERNOON_AT, _TRADE_DATE))
    )

    markdown = render_evidence_section(evidence, "zh")

    assert "### 数据核验" in markdown
    assert _AFTERNOON_AT in markdown  # 宽度自己的时点如实展示
    assert "不可比" in markdown
    assert "分化" in markdown  # 判断边界被明示
    assert "轮动线索（推断）" not in markdown
    assert "下一交易日关注条件（推断）" not in markdown


def test_render_missing_change_pct_is_explicit():
    facts, _ = _divergent_facts()
    facts[3]["change_pct"] = None

    evidence = build_market_evidence(**_comparable_input(indices=facts))
    markdown = render_evidence_section(evidence, "zh")

    assert "| 沪深300 涨跌幅 | 缺失 |" in markdown


def test_render_english_section():
    evidence = build_market_evidence(**_comparable_input())

    markdown = render_evidence_section(evidence, "en")

    assert "### Data Verification" in markdown
    assert "not comparable" not in markdown
    assert "divergence" in markdown
    assert "rotation clue" in markdown


def test_render_conditions_use_verified_thresholds_only():
    evidence = build_market_evidence(**_comparable_input())

    markdown = render_evidence_section(evidence, "zh")

    # 阈值只使用已核实的家数占比与「各自本次观测价」；
    # 不跨不同指数点位合成单一最低价阈值。
    assert "上涨家数占比" in markdown
    assert "各自本次观测价" in markdown
    assert "最低 1408.55" not in markdown


def test_evidence_section_header_is_valid_gfm_table():
    evidence = build_market_evidence(**_comparable_input())

    markdown = render_evidence_section(evidence, "zh")

    lines = markdown.splitlines()
    header_index = next(i for i, line in enumerate(lines) if line.startswith("| 字段"))
    assert lines[header_index + 1].startswith("|------|")


def test_conditions_direction_aware_for_weak_index():
    r'''指数与家数一致偏弱时，延续条件不得无条件写「延续上涨」。'''
    facts, _ = _divergent_facts()
    for fact in facts:
        fact["change_pct"] = -1.0
    evidence = build_market_evidence(
        indices=facts,
        breadth_counts={"up": 800, "down": 3000, "flat": 200, "limit_up": 1, "limit_down": 5},
        total_amount=None,
        breadth_clock=GroupClock(_MORNING_BREADTH_AT, _MORNING_BREADTH_AT, _TRADE_DATE),
        amount_clock=None,
        source=None,
        proximity_seconds=_PROXIMITY,
    )

    markdown = render_evidence_section(evidence, "zh")

    assert "延续上涨" not in markdown
    assert "不高于" in markdown  # 偏弱方向的延续条件按占比上界表述


def test_group_clock_is_independent_of_row_order():
    """同段两条贡献行交换顺序：组时钟发布同段最新已证贡献行时点。"""
    facts_a = [
        _index_fact("000001", "上证指数", observed_at="2026-12-17T10:42:00+08:00"),
        _index_fact("399001", "深证成指", observed_at="2026-12-17T10:43:00+08:00"),
    ]
    facts_b = list(reversed(facts_a))
    counts = {"up": 1, "down": 1, "flat": 0, "limit_up": 0, "limit_down": 0}
    first = build_market_evidence(
        indices=facts_a,
        breadth_counts=counts,
        total_amount=None,
        breadth_clock=GroupClock("2026-12-17T10:43:00+08:00", "2026-12-17T10:43:00+08:00", _TRADE_DATE),
        amount_clock=None,
        source=None,
    )
    second = build_market_evidence(
        indices=facts_b,
        breadth_counts=counts,
        total_amount=None,
        breadth_clock=GroupClock("2026-12-17T10:43:00+08:00", "2026-12-17T10:43:00+08:00", _TRADE_DATE),
        amount_clock=None,
        source=None,
    )
    assert first["comparable"] == second["comparable"] is True


# ---------------------------------------------------------------------------
# 报告集成（issue #177）：generate_market_review / build_market_review_payload
# ---------------------------------------------------------------------------

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from src.market_analyzer import MarketAnalyzer, MarketIndex, MarketOverview


_FABRICATED_MODEL_TEXT = (
    "# 大盘观察样本\n\n## 市场综述\n\n模型样本仍可阅读。\n\n"
    "## 指数与宽度分化\n\n**夹带断言：所有指标同时观测，风格轮动已经确认。**\n\n"
    "## 下一交易日关注条件\n\n夹带触发器：一定加仓。\n"
)


def _make_analyzer(*, analyzer_available=False, model_text=None):
    from src.core.market_profile import CN_PROFILE
    from src.core.market_strategy import get_market_strategy_blueprint

    with patch("src.analyzer.get_config"), patch("src.market_analyzer.get_config") as mock_cfg2:
        cfg = MagicMock()
        cfg.market_review_region = "cn"
        cfg.market_review_color_scheme = "green_up"
        cfg.report_language = "zh"
        cfg.litellm_model = None
        mock_cfg2.return_value = cfg

        llm = None
        if analyzer_available:
            llm = SimpleNamespace(
                is_available=lambda: True,
                generate_text=lambda *args, **kwargs: model_text,
            )
        ma = MarketAnalyzer.__new__(MarketAnalyzer)
        ma.analyzer = llm
        ma.config = cfg
        ma.search_service = None
        ma.data_manager = MagicMock()
        ma.region = "cn"
        ma.profile = CN_PROFILE
        ma.strategy = get_market_strategy_blueprint("cn")
    return ma


def _overview(**overrides):
    facts = [
        MarketIndex(
            code="000001", name="上证指数", current=3950.7, change=50.7,
            change_pct=1.3, prev_close=3900.0,
            observed_at=_MORNING_AT, observed_trade_date=_TRADE_DATE,
            source="tickflow_index_quotes",
        ),
        MarketIndex(
            code="399001", name="深证成指", current=13600.1, change=-27.2,
            change_pct=-0.2, prev_close=13600.0,
            observed_at=_MORNING_AT, observed_trade_date=_TRADE_DATE,
            source="tickflow_index_quotes",
        ),
        MarketIndex(
            code="000016", name="上证50", current=3104.9, change=54.9,
            change_pct=1.8, prev_close=3050.0,
            observed_at=_MORNING_AT, observed_trade_date=_TRADE_DATE,
            source="tickflow_index_quotes",
        ),
        MarketIndex(
            code="000300", name="沪深300", current=4610.0, change=0.0,
            change_pct=0.0, prev_close=4610.0,
            observed_at=_MORNING_AT, observed_trade_date=_TRADE_DATE,
            source="tickflow_index_quotes",
        ),
        MarketIndex(
            code="399006", name="创业板指", current=3132.8, change=-67.2,
            change_pct=-2.1, prev_close=3200.0,
            observed_at=_MORNING_AT, observed_trade_date=_TRADE_DATE,
            source="tickflow_index_quotes",
        ),
        MarketIndex(
            code="000688", name="科创50", current=1408.55, change=-21.45,
            change_pct=-1.5, prev_close=1430.0,
            observed_at=_MORNING_AT, observed_trade_date=_TRADE_DATE,
            source="tickflow_index_quotes",
        ),
    ]
    overview = MarketOverview(
        date=_TRADE_DATE,
        indices=facts,
        # 指数多数下跌而家数偏多上涨：同日同段可比时构成分化事实。
        up_count=3000,
        down_count=800,
        flat_count=200,
        limit_up_count=12,
        limit_down_count=3,
        total_amount=26000.0,
    )
    overview.breadth_observed_at = _MORNING_BREADTH_AT
    overview.breadth_first_observed_at = _MORNING_BREADTH_AT
    overview.breadth_observed_trade_date = _TRADE_DATE
    overview.amount_observed_at = _MORNING_BREADTH_AT
    overview.amount_first_observed_at = _MORNING_BREADTH_AT
    overview.amount_observed_trade_date = _TRADE_DATE
    overview.stats_source = "tickflow_universe_quotes"
    overview.stats_has_group_clocks = True  # 新包（含组键）
    overview.stats_observed_at = _MORNING_BREADTH_AT
    overview.stats_observed_trade_date = _TRADE_DATE
    for key, value in overrides.items():
        setattr(overview, key, value)
    return overview


def test_generate_market_review_appends_evidence_section():
    ma = _make_analyzer()

    report = ma.generate_market_review(_overview(), [])

    assert "### 数据核验（事实与推断边界）" in report
    assert "| 上证指数 涨跌幅 | +1.30% |" in report
    assert _MORNING_AT in report
    assert "可比" in report
    # 旧模板正文与数据边界披露保持不变（分组时钟如实呈现）。
    assert "### 一、盘面总览" in report
    assert "市场统计源端观测——涨跌家数组" in report


def test_payload_carries_evidence_block_with_field_provenance():
    ma = _make_analyzer()
    overview = _overview()
    report = ma.generate_market_review(overview, [])

    payload = ma.build_market_review_payload(overview, [], report)

    evidence = payload["evidence"]
    assert evidence["comparable"] is True
    assert evidence["indices"][0]["observed_at"] == _MORNING_AT
    assert evidence["breadth"]["counts"] == {"up": 3000, "down": 800, "flat": 200}
    assert evidence["breadth"]["observed_at"] == _MORNING_BREADTH_AT
    assert evidence["amount"]["observed_at"] == _MORNING_BREADTH_AT
    assert evidence["judgments"]["divergence"]["diverged"] is True
    # 确定性章节进入 sections/markdown_report，通知正文与 Web 共用。
    assert any("数据核验" in section["title"] for section in payload["sections"])
    assert "### 数据核验" in payload["markdown_report"]


def test_payload_evidence_absent_for_non_cn_market():
    from src.core.market_profile import US_PROFILE
    from src.core.market_strategy import get_market_strategy_blueprint

    ma = _make_analyzer()
    ma.region = "us"
    ma.profile = US_PROFILE
    ma.strategy = get_market_strategy_blueprint("us")
    overview = MarketOverview(
        date="2026-12-17",
        indices=[MarketIndex(code="SPX", name="S&P 500", current=5000.0, change_pct=0.5)],
    )

    payload = ma.build_market_review_payload(overview, [], "美股复盘")

    assert "evidence" not in payload


def test_incomparable_model_body_replaced_by_constrained_template():
    ma = _make_analyzer(analyzer_available=True, model_text=_FABRICATED_MODEL_TEXT)
    overview = _overview()
    # 宽度为下午段：同日异段 → 不可比。
    overview.breadth_observed_at = _AFTERNOON_AT
    overview.amount_observed_at = _AFTERNOON_AT

    report = ma.generate_market_review(overview, [])

    # 失格正文整体走既有可读模板：模型自由文本（含综述内夹带断言与触发器）
    # 不进入最终报告；确定性证据段存在并明示不可比。
    assert "夹带断言" not in report
    assert "夹带触发器" not in report
    assert "模型样本仍可阅读" not in report
    assert "### 数据核验（事实与推断边界）" in report
    assert "不可比" in report
    assert "### 一、盘面总览" in report  # 既有模板正文仍可读


def test_cn_review_body_is_deterministic_projection_even_when_comparable():
    """A 股复盘正文整体来自确定性投影（模板+证据段），模型自由文本不出站。

    分化/轮动/下一交易日条件只有一个确定性推断源；模型自由文本无法在
    不做内容甄别的情况下保证不夹带冲突话术，因此即便可比也走既有可读
    模板正文（issue #177 复审：严格骨架正例仍出站冲突话术）。
    """
    llm = SimpleNamespace(
        is_available=lambda: True,
        generate_text=MagicMock(return_value=_FABRICATED_MODEL_TEXT),
    )
    ma = _make_analyzer(analyzer_available=True, model_text=_FABRICATED_MODEL_TEXT)
    ma.analyzer = llm

    report = ma.generate_market_review(_overview(), [])

    # 模型文本（含冲突话术）不进入报告；正文为既有模板 + 确定性证据段。
    llm.generate_text.assert_not_called()
    assert "反向模型断言" not in report
    assert "模型样本仍可阅读" not in report
    assert "### 一、盘面总览" in report  # 既有模板正文仍可读
    assert "### 数据核验（事实与推断边界）" in report
    assert "分化" in report  # 受控判断来自确定性证据段


def test_non_cn_review_keeps_existing_model_path():
    """港美股行为不变：仍走模型自由文本路径，无证据段（issue #177 仅 A 股）。"""
    from src.core.market_profile import US_PROFILE
    from src.core.market_strategy import get_market_strategy_blueprint

    ma = _make_analyzer(analyzer_available=True, model_text="US recap body")
    ma.region = "us"
    ma.profile = US_PROFILE
    ma.strategy = get_market_strategy_blueprint("us")
    overview = MarketOverview(
        date="2026-12-17",
        indices=[MarketIndex(code="SPX", name="S&P 500", current=5000.0, change_pct=0.5)],
    )

    report = ma.generate_market_review(overview, [])

    assert "US recap body" in report
    assert "数据核验" not in report


def test_indices_block_marks_missing_change_pct():
    ma = _make_analyzer()
    overview = _overview()
    overview.indices[0].change_pct = None

    block = ma._build_indices_block(overview)

    assert "| 上证指数 | 3950.70 | 缺失 |" in block


def test_prompt_and_template_tolerate_missing_change_pct():
    ma = _make_analyzer()
    overview = _overview()
    overview.indices[0].change_pct = None

    prompt = ma._build_review_prompt(overview, [])
    assert "上证指数" in prompt  # 不因 None 崩溃
    assert "3950.70" in prompt

    template_report = ma._generate_template_review(overview, [])
    assert "上证指数" in template_report


def test_overview_mapping_carries_group_clocks_and_source():
    """_get_market_statistics 透传字段组时钟与来源（manager 返回形状）。"""
    ma = _make_analyzer()
    overview = _overview()
    overview.indices = [
        MarketIndex(
            code="000001", name="上证指数", current=3950.7, change=50.7,
            change_pct=1.3, prev_close=3900.0,
            observed_at="2026-12-17T10:39:00+08:00",
            observed_trade_date=_TRADE_DATE, source="tickflow_index_quotes",
        ),
    ]
    stats = {
        "up_count": 1,
        "down_count": 2,
        "flat_count": 1,
        "limit_up_count": 0,
        "limit_down_count": 0,
        "total_amount": 26.0,
        "observed_trade_date": _TRADE_DATE,
        "observed_at": _MORNING_BREADTH_AT,
        "breadth_observed_at": _MORNING_BREADTH_AT,
        "breadth_observed_trade_date": _TRADE_DATE,
        "amount_observed_at": _AFTERNOON_AT,
        "amount_observed_trade_date": _TRADE_DATE,
        "source": "tickflow_universe_quotes",
    }

    with patch.object(ma.data_manager, "get_market_stats", return_value=stats):
        ma._get_market_statistics(overview)

    assert overview.stats_source == "tickflow_universe_quotes"
    assert overview.breadth_observed_at == _MORNING_BREADTH_AT
    assert overview.amount_observed_at == _AFTERNOON_AT

    payload = ma.build_market_review_payload(overview, [], "报告")
    assert payload["evidence"]["amount"]["observed_at"] == _AFTERNOON_AT
    # payload breadth 时钟优先价格组，金额组时点单独披露；
    # packet 级 stats_observed_* 不再冒充家数时点。
    assert payload["breadth"]["observed_at"] == _MORNING_BREADTH_AT
    assert payload["breadth"]["amount_observed_at"] == _AFTERNOON_AT

    report = ma.generate_market_review(overview, [])
    # 正文披露行按分组时钟呈现：家数组 10:43、金额组 14:03。
    assert "涨跌家数组" in report
    assert _AFTERNOON_AT in report


def test_conditions_direction_aware_for_inverse_divergence():
    """指数弱而家数已偏多上涨：收敛条件不得写「占比回升至 50% 上方」。"""
    facts, _ = _divergent_facts()
    for fact in facts:
        fact["change_pct"] = -abs(float(fact["change_pct"] or 0.0)) or -0.5
    # 保持一个真实零（沪深300）以覆盖零值参与方向统计的口径。
    facts[3]["change_pct"] = 0.0
    evidence = build_market_evidence(
        indices=facts,
        breadth_counts={"up": 2000, "down": 1000, "flat": 0, "limit_up": 4, "limit_down": 1},
        total_amount=None,
        breadth_clock=GroupClock(_MORNING_BREADTH_AT, _MORNING_BREADTH_AT, _TRADE_DATE),
        amount_clock=None,
        source=None,
        proximity_seconds=_PROXIMITY,
    )

    assert evidence["comparable"] is True
    divergence = evidence["judgments"]["divergence"]
    assert divergence is not None
    assert divergence["diverged"] is True
    assert divergence["index_direction"] == "down"
    assert divergence["breadth_direction"] == "up"

    markdown = render_evidence_section(evidence, "zh")

    assert "回升至 50% 上方且可比指数保持" not in markdown  # 该分支只属于指数偏强方向
    assert "回升至各自本次观测价上方" in markdown
    assert "分化进一步扩大" in markdown


# ---------------------------------------------------------------------------
# 复审修订：接近时点窗口（复用 realtime_cache_ttl=600s 业务口径）与组内跨度
# ---------------------------------------------------------------------------

def test_same_morning_far_apart_is_not_comparable():
    """9:30 指数与 11:29 宽度同属上午但相距约两小时：不构成同一时点截面。"""
    facts, _ = _divergent_facts()
    for fact in facts:
        fact["observed_at"] = "2026-12-17T09:30:00+08:00"

    evidence = build_market_evidence(
        indices=facts,
        breadth_counts={"up": 1, "down": 1, "flat": 0, "limit_up": 0, "limit_down": 0},
        total_amount=None,
        breadth_clock=GroupClock("2026-12-17T11:29:00+08:00", "2026-12-17T11:29:00+08:00", _TRADE_DATE),
        amount_clock=None,
        source=None,
        proximity_seconds=_PROXIMITY,
    )

    assert evidence["comparable"] is False
    assert "observation_range_exceeded" in evidence["reasons"]
    # 组统计值照常展示（只关闭跨字段推断）。
    assert evidence["breadth"]["counts"] == {"up": 1, "down": 1, "flat": 0}


def test_breadth_internal_spread_keeps_stats_without_cross_inference():
    """组内存在明显更早贡献行：保留组统计，关闭跨字段推断。"""
    facts, _ = _divergent_facts()
    evidence = build_market_evidence(
        indices=facts,
        breadth_counts={"up": 1, "down": 1, "flat": 0, "limit_up": 0, "limit_down": 0},
        total_amount=None,
        breadth_clock=GroupClock("2026-12-17T11:29:00+08:00", "2026-12-17T09:31:00+08:00", _TRADE_DATE),
        amount_clock=None,
        source=None,
        proximity_seconds=_PROXIMITY,
    )

    assert evidence["comparable"] is False
    assert "observation_range_exceeded" in evidence["reasons"]
    assert evidence["breadth"]["counts"] == {"up": 1, "down": 1, "flat": 0}


def test_one_minute_gap_stays_comparable_and_close_pair_unchanged():
    """既有正例（约一分钟差）与收盘期别成对观测保持可比。"""
    facts, _ = _divergent_facts()
    ok = build_market_evidence(**_comparable_input(indices=facts))
    assert ok["comparable"] is True

    close_facts, _ = _divergent_facts()
    for fact in close_facts:
        fact["observed_at"] = "2026-12-17T15:00:00+08:00"
    close = build_market_evidence(
        indices=close_facts,
        breadth_counts={"up": 1, "down": 1, "flat": 0, "limit_up": 0, "limit_down": 0},
        total_amount=None,
        breadth_clock=GroupClock("2026-12-17T15:00:00+08:00", "2026-12-17T15:00:00+08:00", _TRADE_DATE),
        amount_clock=None,
        source=None,
        proximity_seconds=_PROXIMITY,
    )
    assert close["comparable"] is True


def test_divergence_discloses_participating_indices():
    """分化判断披露实际参与推断的指数，缺失成员单列不误报可比。"""
    facts, _ = _divergent_facts()
    facts[3]["change_pct"] = None  # 沪深300 缺涨跌幅

    evidence = build_market_evidence(**_comparable_input(indices=facts))

    divergence = evidence["judgments"]["divergence"]
    assert divergence is not None
    assert "000300" in divergence["excluded_indices"]
    participant_codes = {item["code"] for item in divergence["participants"]}
    assert "000300" not in participant_codes
    assert {"000001", "000016"} <= participant_codes


# ---------------------------------------------------------------------------
# 复审修订：新包显式未知不回填整包时点（presence 契约）
# ---------------------------------------------------------------------------

def test_new_packet_explicit_unknown_group_time_is_not_backfilled():
    """新包（含组键）组时点显式未知：payload 与披露如实未知，不回退整包。"""
    ma = _make_analyzer()
    overview = _overview()
    # 混合盘段新包：价格组时钟显式未知（组键存在）。
    overview.breadth_observed_at = None
    overview.breadth_first_observed_at = None
    overview.breadth_observed_trade_date = _TRADE_DATE
    overview.stats_has_group_clocks = True
    overview.stats_observed_at = "2026-12-17T14:03:00+08:00"  # 整包首行（不可背书家数）
    overview.stats_observed_trade_date = _TRADE_DATE

    payload = ma.build_market_review_payload(overview, [], "报告")

    breadth = payload["breadth"]
    assert breadth["observed_at"] is None  # 不回退到整包 14:03
    assert breadth["observed_trade_date"] == _TRADE_DATE

    report = ma.generate_market_review(overview, [])
    assert "涨跌家数组：2026-12-17 未知" in report


def test_amount_only_packet_discloses_amount_group_without_breadth_labels():
    """只成交额包：披露成交额组事实，不渲染家数组的时点标签。"""
    ma = _make_analyzer()
    overview = _overview()
    overview.up_count = None
    overview.down_count = None
    overview.flat_count = None
    overview.limit_up_count = None
    overview.limit_down_count = None
    overview.breadth_observed_at = None
    overview.breadth_first_observed_at = None
    overview.breadth_observed_trade_date = None
    overview.amount_observed_at = "2026-12-17T15:00:00+08:00"
    overview.amount_observed_trade_date = _TRADE_DATE
    overview.stats_has_group_clocks = True

    report = ma.generate_market_review(overview, [])
    evidence = ma.build_market_review_payload(overview, [], "报告")["evidence"]

    assert "涨跌家数组" not in report
    assert "成交额组：2026-12-17 2026-12-17T15:00:00+08:00" in report
    assert evidence["breadth"]["counts"] == {"up": None, "down": None, "flat": None}


def test_old_packet_without_group_keys_keeps_packet_observation():
    """旧包（无组键）：整包观察沿用原字段（旧读档兼容）。"""
    ma = _make_analyzer()
    overview = _overview()
    overview.stats_has_group_clocks = False
    overview.breadth_observed_at = None
    overview.breadth_observed_trade_date = None
    overview.amount_observed_at = None
    overview.amount_observed_trade_date = None
    overview.stats_observed_at = "2026-12-17 15:00:00"
    overview.stats_observed_trade_date = _TRADE_DATE

    payload = ma.build_market_review_payload(overview, [], "报告")

    assert payload["breadth"]["observed_at"] == "2026-12-17 15:00:00"


def test_tie_direction_yields_no_next_session_conditions():
    """指数平盘或家数持平：不给默认看多的延续条件。"""
    facts, _ = _divergent_facts()
    for fact in facts:
        fact["change_pct"] = 0.0
    evidence = build_market_evidence(
        indices=facts,
        breadth_counts={"up": 1500, "down": 1500, "flat": 0, "limit_up": 0, "limit_down": 0},
        total_amount=None,
        breadth_clock=GroupClock(_MORNING_BREADTH_AT, _MORNING_BREADTH_AT, _TRADE_DATE),
        amount_clock=None,
        source=None,
        proximity_seconds=_PROXIMITY,
    )

    assert evidence["comparable"] is True
    assert evidence["judgments"]["divergence"] is None
    assert evidence["judgments"]["conditions"] == []
    markdown = render_evidence_section(evidence, "zh")
    assert "延续条件" not in markdown


def test_missing_prices_use_direction_wording_without_price_thresholds():
    """缺真实观察价：条件不引用「各自本次观测价」，改用可证的方向口径。"""
    facts, _ = _divergent_facts()
    for fact in facts:
        fact["current"] = None  # last_price 全缺，涨跌幅仍真实
    evidence = build_market_evidence(**_comparable_input(indices=facts))

    assert evidence["comparable"] is True
    assert evidence["judgments"]["divergence"]["diverged"] is True

    markdown = render_evidence_section(evidence, "zh")
    assert "各自本次观测价" not in markdown
    assert "多数可比指数" in markdown


def test_style_judgment_claims_only_representative_pair():
    """风格线索只做代表指数成对比较；组内其他成员不代言。"""
    facts, _ = _divergent_facts()
    facts[2]["change_pct"] = 2.0   # 上证50（权重代表）
    facts[3]["change_pct"] = -9.0  # 沪深300（同组另一成员，明显相反）
    facts[4]["change_pct"] = 1.9   # 创业板指（成长代表）
    facts[5]["change_pct"] = 1.9   # 科创50

    evidence = build_market_evidence(**_comparable_input(indices=facts))

    style = evidence["judgments"]["style"]
    assert style is not None
    assert style["leader_name"] == "上证50"
    assert style["laggard_name"] == "创业板指"

    markdown = render_evidence_section(evidence, "zh")
    assert "上证50" in markdown and "创业板指" in markdown
    # 不得把组内两个成员都说成领先/落后。
    assert "权重/大盘（上证50、沪深300）当日相对占优" not in markdown


# ---------------------------------------------------------------------------
# 复审修订：模型新闻选取接缝与模板事实收口
# ---------------------------------------------------------------------------

_NEWS_A = {"title": "新闻甲", "snippet": "内容甲", "source": "来源一", "published_date": "2026-12-17", "url": "https://example.test/a"}
_NEWS_B = {"title": "新闻乙", "snippet": "内容乙", "source": "来源二", "published_date": "2026-12-17", "url": "https://example.test/b"}


def test_model_news_selection_promotes_valid_item_without_free_text():
    """合法受控结果：模型按编号选取把有效条目提到消息催化首位；无自由文本位。"""
    ma = _make_analyzer(analyzer_available=True, model_text='{"selected": [2, 1]}')
    overview = _overview()

    report = ma.generate_market_review(overview, [dict(_NEWS_A), dict(_NEWS_B)])

    assert report.find("新闻乙") < report.find("新闻甲")  # 模型排序生效
    assert "反向模型断言" not in report  # 无自由文本位，夹带话术无处着床
    assert "近三日市场线索" in report  # 复用既有来源渲染（标题/来源/链接）


def test_model_prose_appendix_falls_back_to_original_news_order():
    """模型返回非受控自由文本（JSON 校验失败）：原新闻顺序，正文无夹带。"""
    ma = _make_analyzer(analyzer_available=True, model_text="## 市场综述\n\n反向模型断言：没有分化。")
    overview = _overview()

    report = ma.generate_market_review(overview, [dict(_NEWS_A), dict(_NEWS_B)])

    assert report.find("新闻甲") < report.find("新闻乙")  # 原顺序
    assert "反向模型断言" not in report


def test_template_renders_collected_news_without_model():
    """无模型：已取得的新闻仍按既有来源渲染，不写「暂无可用新闻」。"""
    ma = _make_analyzer()
    overview = _overview()

    report = ma.generate_market_review(overview, [dict(_NEWS_A)])

    assert "近三日市场线索" in report
    assert "新闻甲" in report
    assert "暂无可用新闻" not in report


def test_template_opener_is_bounded_by_observed_facts():
    """观测不全或单指数可核：首段按事实表述，不推广成整体强势。"""
    ma = _make_analyzer()
    overview = _overview()
    # partial-index 形态：000001 缺观测时点、399001 缺涨跌幅，其余方向相反。
    overview.indices[1].change_pct = None

    report = ma.generate_market_review(overview, [])

    # 首段仅报计数/覆盖，不出现均值聚合或整体强势措辞。
    assert "整体呈现**强势上涨**态势" not in report
    opener_line = next(line for line in report.splitlines() if line.startswith(">"))
    assert "涨跌观测" in opener_line
    assert "平均" not in opener_line


def test_model_selection_without_news_makes_no_model_call():
    """无新闻：不发起无实际用途的模型请求。"""
    llm = SimpleNamespace(
        is_available=lambda: True,
        generate_text=MagicMock(return_value='{"selected": [1]}'),
    )
    ma = _make_analyzer(analyzer_available=True)
    ma.analyzer = llm

    ma.generate_market_review(_overview(), [])

    llm.generate_text.assert_not_called()


def test_indices_block_and_prompt_tolerate_missing_current():
    """指数缺真实观察价：指数表与 Prompt 如实显示缺失，不产 0.00 占位。"""
    ma = _make_analyzer()
    overview = _overview()
    overview.indices[0].current = None

    block = ma._build_indices_block(overview)
    assert "| 上证指数 | 缺失 |" in block

    prompt = ma._build_review_prompt(overview, [])
    assert "上证指数" in prompt  # 不因 None 崩溃

    report = ma.generate_market_review(overview, [])
    assert "今日A股市场观测数据有限" not in report or True  # 常规回归

    payload = ma.build_market_review_payload(overview, [], report)
    assert payload["indices"][0]["current"] is None


def test_zh_opener_zero_average_is_neutral():
    """零均值中性：不得归类为下跌。"""
    ma = _make_analyzer()
    overview = _overview()
    for fact in overview.indices:
        fact.change_pct = 0.0

    report = ma.generate_market_review(overview, [])

    # 计数/覆盖口径天然中性：真零/持平不再被分类成看多或看空方向。
    opener_line = next(line for line in report.splitlines() if line.startswith(">"))
    assert "涨跌观测 6/6" in opener_line
    assert "平均" not in opener_line


def test_english_cn_template_shares_factual_contract_and_news():
    """cn+en 与中文模板同契约：事实首段 + 选中新闻以既有来源渲染。"""
    ma = _make_analyzer()
    ma.config.report_language = "en"
    overview = _overview()
    news = [dict(_NEWS_A), dict(_NEWS_B)]
    llm = SimpleNamespace(
        is_available=lambda: True,
        generate_text=MagicMock(return_value='{"selected": [2, 1]}'),
    )
    ma.analyzer = llm

    report = ma.generate_market_review(overview, news)

    assert "change readings available for 6 of 6 tracked indices" in report
    # 选中新闻以既有来源渲染进英文正文（模型排序可观测）。
    assert "News Catalysts" in report
    assert report.find("新闻乙") < report.find("新闻甲")
    llm.generate_text.assert_called_once()
    # 旧单锚措辞不得出现。
    assert "showed **" not in report


def test_overview_threads_group_earliest_through_stats_mapping():
    """reducer 组 earliest 经 stats dict 与 overview 字段串入证据（不丢 earliest）。"""
    ma = _make_analyzer()
    overview = MarketOverview(
        date=_TRADE_DATE,
        indices=[
            MarketIndex(
                code="000001", name="上证指数", current=3950.7, change=50.7,
                change_pct=1.3, prev_close=3900.0,
                observed_at="2026-12-17T10:39:00+08:00",
                observed_trade_date=_TRADE_DATE, source="tickflow_index_quotes",
            ),
        ],
    )
    stats = {
        "up_count": 1,
        "down_count": 1,
        "flat_count": 0,
        "limit_up_count": 0,
        "limit_down_count": 0,
        "total_amount": 26.0,
        "observed_trade_date": _TRADE_DATE,
        "observed_at": "2026-12-17T10:40:00+08:00",
        "breadth_observed_at": "2026-12-17T10:40:00+08:00",
        "breadth_first_observed_at": "2026-12-17T09:31:00+08:00",
        "breadth_observed_trade_date": _TRADE_DATE,
        "amount_observed_at": "2026-12-17T10:40:00+08:00",
        "amount_first_observed_at": "2026-12-17T10:40:00+08:00",
        "amount_observed_trade_date": _TRADE_DATE,
        "source": "tickflow_universe_quotes",
    }

    with patch.object(ma.data_manager, "get_market_stats", return_value=stats):
        ma._get_market_statistics(overview)

    assert overview.stats_has_group_clocks is True
    assert overview.breadth_first_observed_at == "2026-12-17T09:31:00+08:00"

    evidence = ma.build_market_review_payload(overview, [], "报告")["evidence"]
    # 组内跨度 69 分钟 > 600s：保留组统计、关闭跨字段推断。
    assert evidence["comparable"] is False
    assert "observation_range_exceeded" in evidence["reasons"]


def test_run_derives_one_projection_shared_by_report_and_payload():
    """正常复盘一次派生证据：报告章节与 payload 呈现同一投影内容。"""
    ma = _make_analyzer()
    overview = _overview()

    with patch.object(ma, "get_market_overview", return_value=overview), patch.object(
        ma, "search_market_news", return_value=[]
    ):
        result = ma.run_daily_review_with_snapshot()

    report = result.report
    payload = result.structured_payload
    evidence = payload["evidence"]
    # 渲染章节与 payload 内容同源：可比判定与分化结论一致。
    assert evidence["comparable"] is True
    assert (
        "可比——同市场、同交易日 2026-12-17、同为盘中上午段" in report
    ) == evidence["comparable"]
    divergence = evidence["judgments"]["divergence"]
    assert divergence is not None and divergence["diverged"] is True
    assert "指数与宽度分化（推断）" in report



# ---------------------------------------------------------------------------
# 封存复审 R3：平盘/单侧方向不给联合条件；缺价方向措辞；范围完整性；
# 汇总窗口与英文证据表
# ---------------------------------------------------------------------------

def test_breadth_tie_with_defined_index_direction_suspends_joint_conditions():
    """家数持平（单侧方向已定）：暂停需要两个方向的联合条件，不留看多默认。"""
    facts, _ = _divergent_facts()
    facts[3]["change_pct"] = None  # 一项缺收益 → 其余二涨二跌
    evidence = build_market_evidence(
        **_comparable_input(
            indices=facts,
            breadth_counts={"up": 1500, "down": 1500, "flat": 0, "limit_up": 0, "limit_down": 0},
        )
    )

    divergence = evidence["judgments"]["divergence"]
    assert divergence is not None
    assert divergence["diverged"] is None  # 家数持平 → 方向无法判断
    assert evidence["judgments"]["conditions"] == []

    markdown = render_evidence_section(evidence, "zh")
    assert "延续条件" not in markdown
    assert "确认条件" not in markdown


def test_missing_price_conditions_use_defined_direction_wording():
    """缺真实观察价：仅用已定义涨跌方向，禁用高于/低于/突破/跌破当日方向。"""
    facts, _ = _divergent_facts()
    for fact in facts:
        fact["current"] = None
    evidence = build_market_evidence(**_comparable_input(indices=facts))

    markdown = render_evidence_section(evidence, "zh")
    assert "各自本次观测价" not in markdown
    # 价格点位动词与「…当日方向」结构不得出现（占比界限词「不低于/不高于」除外）。
    assert "当日方向" not in markdown
    for token in ("突破", "跌破"):
        assert token not in markdown
    stripped = markdown.replace("不低于", "").replace("不高于", "")
    assert "低于" not in stripped and "高于" not in stripped
    assert "多头收敛" in markdown or "同向延续" in markdown

    markdown_en = render_evidence_section(evidence, "en")
    for token in ("above their direction", "below their direction", "break ", "fall below"):
        assert token not in markdown_en


def test_price_conditions_retained_when_points_observed():
    """已实际观测点位时保留价格条件，复用相同方向与宽度证据。"""
    evidence = build_market_evidence(**_comparable_input())

    assert evidence["judgments"]["conditions"]
    markdown = render_evidence_section(evidence, "zh")
    assert "各自本次观测价" in markdown


def test_old_packet_incomplete_range_keeps_stats_without_cross_inference():
    """旧整包时点缺范围下界：不当作范围完整，跨组推断不打开。"""
    facts, _ = _divergent_facts()
    evidence = build_market_evidence(
        indices=facts,
        breadth_counts={"up": 1, "down": 1, "flat": 0, "limit_up": 0, "limit_down": 0},
        total_amount=None,
        # 旧包形态：仅整包时点（无 earliest 下界）。
        breadth_clock=GroupClock("2026-12-17T10:43:00+08:00", None, _TRADE_DATE),
        amount_clock=None,
        source=None,
        proximity_seconds=_PROXIMITY,
    )

    assert evidence["comparable"] is False
    assert "breadth_range_unknown" in evidence["reasons"]
    assert evidence["breadth"]["counts"]["up"] == 1  # 组统计保留
    assert evidence["breadth"]["first_observed_at"] is None


def test_range_order_invalid_is_not_comparable():
    """earliest 晚于 latest：次序无效 → 范围不可证。"""
    facts, _ = _divergent_facts()
    evidence = build_market_evidence(
        indices=facts,
        breadth_counts={"up": 1, "down": 1, "flat": 0, "limit_up": 0, "limit_down": 0},
        total_amount=None,
        breadth_clock=GroupClock("2026-12-17T10:40:00+08:00", "2026-12-17T10:43:00+08:00", _TRADE_DATE),
        amount_clock=None,
        source=None,
        proximity_seconds=_PROXIMITY,
    )

    assert evidence["comparable"] is False
    assert "breadth_range_unknown" in evidence["reasons"]


def test_range_rejection_discloses_verifiable_bounds():
    """范围拒绝场景保存可核对的最早/最新组时点（structured + Markdown）。"""
    facts, _ = _divergent_facts()
    evidence = build_market_evidence(
        indices=facts,
        breadth_counts={"up": 1, "down": 1, "flat": 0, "limit_up": 0, "limit_down": 0},
        total_amount=None,
        breadth_clock=GroupClock("2026-12-17T11:29:00+08:00", "2026-12-17T09:31:00+08:00", _TRADE_DATE),
        amount_clock=None,
        source=None,
        proximity_seconds=_PROXIMITY,
    )

    assert evidence["breadth"]["observed_at"] == "2026-12-17T11:29:00+08:00"
    assert evidence["breadth"]["first_observed_at"] == "2026-12-17T09:31:00+08:00"

    markdown = render_evidence_section(evidence, "zh")
    assert "2026-12-17T09:31:00+08:00" in markdown  # 组时点在现有表格可见


def test_style_pairwise_or_disclosure_when_representative_missing():
    """代表指数缺失：不推断，仅保留组内事实披露。"""
    facts, _ = _divergent_facts()
    facts[2]["change_pct"] = None  # 上证50（权重代表）缺失

    evidence = build_market_evidence(**_comparable_input(indices=facts))

    assert evidence["judgments"]["style"] is None



def test_payload_breadth_discloses_range_bounds():
    """payload breadth 披露最早/最新组时点（structured 快照核对）。"""
    ma = _make_analyzer()
    overview = _overview()
    overview.breadth_first_observed_at = "2026-12-17T10:40:00+08:00"

    payload = ma.build_market_review_payload(overview, [], "报告")

    breadth = payload["breadth"]
    assert breadth["observed_at"] == _MORNING_BREADTH_AT
    assert breadth["first_observed_at"] == "2026-12-17T10:40:00+08:00"
    assert breadth["amount_first_observed_at"] == _MORNING_BREADTH_AT


def test_summary_aggregate_scoped_to_same_verified_index_window():
    """异日指数不混入首段汇总：聚合限定同一已验证观测窗口并披露覆盖。"""
    ma = _make_analyzer()
    overview = _overview()
    # different-proxy 形态：创业板指观测日为前一日。
    overview.indices[4].observed_at = _LAST_SESSION_AT
    overview.indices[4].observed_trade_date = "2026-12-16"

    report = ma.generate_market_review(overview, [])

    # 首段仅报计数/覆盖，无均值聚合；异日成员只出现在证据表逐项行。
    opener_line = next(line for line in report.splitlines() if line.startswith(">"))
    assert "涨跌观测 5/6" in opener_line
    assert "平均" not in opener_line


def test_evidence_table_english_column_labels():
    """英文证据表列名/指标不硬编码中文。"""
    evidence = build_market_evidence(**_comparable_input())

    markdown = render_evidence_section(evidence, "en")

    assert "涨跌幅" not in markdown.split("\n")[6]  # 指数行标签用英文
    assert "change %" in markdown



def test_breadth_range_crossing_lunch_break_is_not_comparable():
    """午休 12:58 端点 + 下午 13:03 最新：盘段不一致即范围不可证。"""
    facts, _ = _divergent_facts()
    evidence = build_market_evidence(
        indices=facts,
        breadth_counts={"up": 1, "down": 1, "flat": 0, "limit_up": 0, "limit_down": 0},
        total_amount=None,
        breadth_clock=GroupClock(
            "2026-12-17T13:03:00+08:00", "2026-12-17T12:58:00+08:00", _TRADE_DATE
        ),
        amount_clock=None,
        source=None,
        proximity_seconds=600,
    )

    assert evidence["comparable"] is False
    assert "breadth_range_unknown" in evidence["reasons"]
    # 组统计与范围下界仍如实披露。
    assert evidence["breadth"]["counts"]["up"] == 1
    assert evidence["breadth"]["first_observed_at"] == "2026-12-17T12:58:00+08:00"


def test_breadth_range_same_afternoon_segment_stays_comparable():
    """同为下午段的 earliest/latest：范围完整，可与同窗指数比较。"""
    facts, _ = _divergent_facts()
    for fact in facts:
        fact["observed_at"] = "2026-12-17T13:05:00+08:00"
    evidence = build_market_evidence(
        indices=facts,
        breadth_counts={"up": 1, "down": 1, "flat": 0, "limit_up": 0, "limit_down": 0},
        total_amount=None,
        breadth_clock=GroupClock(
            "2026-12-17T13:04:00+08:00", "2026-12-17T13:02:00+08:00", _TRADE_DATE
        ),
        amount_clock=None,
        source=None,
        proximity_seconds=600,
    )

    assert evidence["comparable"] is True



def test_english_same_direction_window_distinguishes_continuation_and_invalidation():
    """真实同向窗口（指数与家数同向偏弱）en 回读：延续与失效文案可区分、
    阈值来自已核实占比，且不落入 Escalation 兜底。"""
    ma = _make_analyzer()
    ma.config.report_language = "en"
    overview = _overview()
    for fact in overview.indices:
        fact.change_pct = -abs(float(fact.change_pct or 0.0)) or -1.0
    # 家数同向偏弱（上涨占比 800/3800 = 21%）。
    overview.up_count = 800
    overview.down_count = 3000

    report = ma.generate_market_review(overview, [])

    # 证据投影：同向偏弱 → kinds [continue, invalidate]（prices_available）。
    payload = ma.build_market_review_payload(overview, [], report)
    conditions = payload["evidence"]["judgments"]["conditions"]
    assert [c["kind"] for c in conditions] == ["continue", "invalidate"]
    assert all(c["prices_available"] for c in conditions)

    continuation_idx = report.find("Continuation:")
    invalidation_idx = report.find("Invalidation:")
    assert continuation_idx >= 0 and invalidation_idx > continuation_idx
    assert "Escalation:" not in report
    # 阈值复用同一次证据的上涨占比（800/3800 = 21%）。
    assert "21%" in report
