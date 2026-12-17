# -*- coding: utf-8 -*-
"""Tests for Issue #1390 P0 decision action taxonomy helpers."""

import pytest

from src.schemas.decision_action import (
    build_action_fields,
    localize_action_label,
    normalize_decision_action,
    resolve_public_decision_action,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("strong_buy", "buy"),
        ("强烈买入", "buy"),
        ("买入", "buy"),
        ("布局", "buy"),
        ("建仓", "buy"),
        ("add", "add"),
        ("加仓", "add"),
        ("增持", "add"),
        ("accumulate", "add"),
        ("hold", "hold"),
        ("持有", "hold"),
        ("持有观察", "hold"),
        ("洗盘观察", "hold"),
        ("watch", "watch"),
        ("观望", "watch"),
        ("等待", "watch"),
        ("wait", "watch"),
        ("reduce", "reduce"),
        ("减仓", "reduce"),
        ("trim", "reduce"),
        ("sell", "sell"),
        ("卖出", "sell"),
        ("清仓", "sell"),
        ("strong_sell", "sell"),
        ("强烈卖出", "sell"),
        ("avoid", "avoid"),
        ("回避", "avoid"),
        ("规避", "avoid"),
        ("不建议买入", "avoid"),
        ("避免买入", "avoid"),
        ("do not buy", "avoid"),
        ("alert", "alert"),
        ("风险预警", "alert"),
        ("警惕", "alert"),
        ("触发告警", "alert"),
        ("risk alert", "alert"),
    ],
)
def test_normalize_decision_action_matrix(value: str, expected: str) -> None:
    assert normalize_decision_action(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "",
        None,
        "观察",
        "等待突破后买入",
        "waiting to buy",
        "买入或卖出",
        "buy or sell",
        "买盘增强，继续观察",
        "卖压缓解，继续观察",
        "卖方评级分歧",
        "no buyback announced",
        "cannot buyback shares now",
        "share buy-back announced",
        "share buy back announced",
        "no selloff risk",
        "not selloff yet",
        "sell-off risk remains low",
        "sell off risk remains low",
        "no sell-off pressure",
        "risk alert, avoid buying",
        "风险预警，避免买入",
        "普通复盘说明",
    ],
)
def test_normalize_decision_action_unknown_or_ambiguous_returns_none(value: str | None) -> None:
    assert normalize_decision_action(value) is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("暂不买入", "avoid"),
        ("不要买入", "avoid"),
        ("不宜买入", "avoid"),
        ("先不买入", "avoid"),
        ("无需买入", "avoid"),
        ("无须买入", "avoid"),
        ("不建议建仓", "avoid"),
        ("暂不建仓", "avoid"),
        ("无需建仓", "avoid"),
        ("无须建仓", "avoid"),
        ("不建议布局", "avoid"),
        ("先不布局", "avoid"),
        ("无需布局", "avoid"),
        ("无须布局", "avoid"),
        ("no buy", "avoid"),
        ("no need to buy", "avoid"),
        ("need not buy", "avoid"),
        ("cannot buy", "avoid"),
        ("can't buy", "avoid"),
        ("not a buy yet", "avoid"),
        ("not to buy", "avoid"),
        ("not a strong buy", "avoid"),
        ("not an aggressive buy", "avoid"),
        ("not recommended to buy", "avoid"),
        ("avoid buying", "avoid"),
        ("avoid buying into weakness", "avoid"),
        ("不建议加仓", "hold"),
        ("无须加仓", "hold"),
        ("no add", "hold"),
        ("no need to add", "hold"),
        ("need not add", "hold"),
        ("cannot add", "hold"),
        ("not to add", "hold"),
        ("no accumulate", "hold"),
        ("can't accumulate", "hold"),
        ("not to accumulate", "hold"),
        ("不建议卖出", "hold"),
        ("无需卖出", "hold"),
        ("无须卖出", "hold"),
        ("不要卖出", "hold"),
        ("暂不卖出", "hold"),
        ("no sell", "hold"),
        ("no need to sell", "hold"),
        ("cannot sell", "hold"),
        ("can't sell", "hold"),
        ("not a sell yet", "hold"),
        ("not to sell", "hold"),
        ("无需减仓", "hold"),
        ("无须减仓", "hold"),
        ("no reduce", "hold"),
        ("no need to reduce", "hold"),
        ("cannot reduce", "hold"),
        ("not to reduce", "hold"),
        ("no trim", "hold"),
        ("can't trim", "hold"),
        ("not a trim yet", "hold"),
        ("not to trim", "hold"),
        ("avoid selling into weakness", "hold"),
        ("avoid trimming before earnings", "hold"),
        ("avoid reducing exposure before earnings", "hold"),
        ("不建议清仓", "hold"),
    ],
)
def test_normalize_decision_action_handles_negated_trade_actions(value: str, expected: str) -> None:
    assert normalize_decision_action(value) == expected


@pytest.mark.parametrize(
    "advice",
    [
        "无需买入，等待确认",
        "无须建仓，继续观察",
        "无需布局，等待突破",
        "no buy until breakout",
        "no need to buy before confirmation",
        "cannot buy before confirmation",
        "can't buy before confirmation",
        "not a buy yet",
        "not to buy",
    ],
)
def test_build_action_fields_prioritizes_negated_buy_advice_over_embedded_buy_phrase(advice: str) -> None:
    assert build_action_fields(operation_advice=advice) == {
        "action": "avoid",
        "action_label": "回避",
    }


@pytest.mark.parametrize(
    "advice",
    [
        "无须加仓，维持仓位",
        "无需卖出，继续持有",
        "无须减仓，等待确认",
        "no add before confirmation",
        "cannot add before confirmation",
        "no need to accumulate here",
        "can't accumulate here",
        "no sell before earnings",
        "cannot sell before earnings",
        "no need to reduce exposure",
        "can't reduce exposure",
        "no trim while trend holds",
        "cannot trim while trend holds",
        "not a sell yet",
        "not a trim yet",
        "not to sell",
        "not to trim",
        "avoid selling into weakness",
        "avoid trimming before earnings",
        "avoid reducing exposure before earnings",
    ],
)
def test_build_action_fields_prioritizes_negated_hold_advice_over_embedded_trade_phrase(advice: str) -> None:
    assert build_action_fields(operation_advice=advice) == {
        "action": "hold",
        "action_label": "持有",
    }


@pytest.mark.parametrize(
    "advice",
    [
        "risk alert, avoid buying",
        "风险预警，避免买入",
    ],
)
def test_build_action_fields_keeps_multi_guard_advice_empty(advice: str) -> None:
    assert build_action_fields(operation_advice=advice) == {
        "action": None,
        "action_label": None,
    }


@pytest.mark.parametrize(
    "advice",
    [
        "买盘增强，继续观察",
        "卖压缓解，继续观察",
        "卖方评级分歧",
    ],
)
def test_build_action_fields_keeps_chinese_financial_context_empty(advice: str) -> None:
    assert build_action_fields(operation_advice=advice) == {
        "action": None,
        "action_label": None,
    }


@pytest.mark.parametrize(
    "advice",
    [
        "no buyback announced",
        "cannot buyback shares now",
        "no selloff risk",
        "not selloff yet",
    ],
)
def test_build_action_fields_keeps_financial_compound_terms_empty(advice: str) -> None:
    assert build_action_fields(operation_advice=advice) == {
        "action": None,
        "action_label": None,
    }


@pytest.mark.parametrize(
    "advice",
    [
        "share buy-back announced",
        "share buy back announced",
        "sell-off risk remains low",
        "sell off risk remains low",
        "no sell-off pressure",
    ],
)
def test_build_action_fields_keeps_hyphenated_financial_compound_terms_empty(advice: str) -> None:
    assert build_action_fields(operation_advice=advice) == {
        "action": None,
        "action_label": None,
    }


@pytest.mark.parametrize(
    ("advice", "expected_action", "expected_label"),
    [
        ("buy after sell-off", "buy", "买入"),
        ("sell after buy-back rumor", "sell", "卖出"),
    ],
)
def test_financial_compound_mask_preserves_separate_action_terms(
    advice: str,
    expected_action: str,
    expected_label: str,
) -> None:
    assert normalize_decision_action(advice) == expected_action
    assert build_action_fields(operation_advice=advice) == {
        "action": expected_action,
        "action_label": expected_label,
    }


def test_localize_action_label_uses_report_language() -> None:
    assert localize_action_label("avoid", "zh") == "回避"
    assert localize_action_label("avoid", "en") == "Avoid"


def test_build_action_fields_respects_market_review_exclusion() -> None:
    fields = build_action_fields(
        operation_advice="买入",
        explicit_action="buy",
        report_type="market_review",
    )

    assert fields == {"action": None, "action_label": None}


def test_build_action_fields_prefers_explicit_action_over_advice() -> None:
    fields = build_action_fields(
        operation_advice="买入",
        explicit_action="watch",
        report_language="zh",
    )

    assert fields == {"action": "watch", "action_label": "观望"}


def test_build_action_fields_keeps_empty_action_without_advice_or_explicit_action() -> None:
    fields = build_action_fields(
        operation_advice=None,
        report_language="zh",
    )

    assert fields == {"action": None, "action_label": None}


def test_normalize_keeps_buy_when_second_sentence_limits_margin() -> None:
    """Issue #172: a margin/leverage caveat in a later clause is a financial
    compound, not a negation of the whole advice."""
    for advice in (
        "Buy on pullbacks. Never buy on margin.",
        "Buy on pullbacks. Not recommended to buy on margin.",
        "Buy on pullbacks. Do not buy with leverage.",
    ):
        assert normalize_decision_action(advice) == "buy"

    assert normalize_decision_action("Not recommended to buy on margin.") is None
    assert normalize_decision_action("Not only a strong buy") == "buy"


def test_normalize_ambiguous_multiclause_advice_returns_none() -> None:
    """Issue #172: "Wait. Buy now." mixes a watch clause with a genuine buy
    clause; the guardrail handles it as aggressive, while the display taxonomy
    keeps ambiguous multi-clause advice unresolved."""
    assert normalize_decision_action("Wait. Buy now.") is None


def test_resolve_public_action_conservative_precedence() -> None:
    """Issue #172 review: one shared resolution for report badge and emitted
    action fields — resolved negation beats stale positive action, final
    conservative action beats stale positive prose, agreement passes through."""
    from src.schemas.decision_action import resolve_public_decision_action

    # unambiguous negated advice must not preserve stale buy
    assert (
        resolve_public_decision_action(
            operation_advice="Not a strong buy. Keep exposure low.",
            explicit_action="buy",
        )
        == "avoid"
    )
    assert (
        resolve_public_decision_action(
            operation_advice="Never buy now.",
            explicit_action="buy",
        )
        == "avoid"
    )
    # final conservative action stays authoritative over stale positive prose
    assert (
        resolve_public_decision_action(
            operation_advice="建议买入",
            explicit_action="sell",
        )
        == "sell"
    )
    # genuine agreement and ambiguity keep existing behavior
    assert (
        resolve_public_decision_action(
            operation_advice="买入",
            explicit_action="buy",
        )
        == "buy"
    )
    assert (
        resolve_public_decision_action(
            operation_advice="买入或卖出",
            explicit_action="watch",
        )
        == "watch"
    )
    # aggressive multi-action prose stays ambiguous for the eight-state
    # taxonomy (existing documented contract); the guardrail's own marker
    # logic owns the softening decision for those
    assert (
        resolve_public_decision_action(
            operation_advice="立即买入并积极加仓",
            explicit_action=None,
        )
        is None
    )


def test_build_action_fields_resolves_negated_advice_over_stale_buy() -> None:
    """Emitted action fields must not keep a stale buy when the advice is a
    clearly negated non-buy instruction."""
    assert build_action_fields(
        operation_advice="Not a strong buy. Keep exposure low.",
        explicit_action="buy",
        report_language="en",
    ) == {"action": "avoid", "action_label": "Avoid"}

    assert build_action_fields(
        operation_advice="Never buy now.",
        explicit_action="buy",
        report_language="zh",
    ) == {"action": "avoid", "action_label": "回避"}

    # final Compass sell over old positive advice stays sell
    assert build_action_fields(
        operation_advice="建议买入",
        explicit_action="sell",
        report_language="zh",
    ) == {"action": "sell", "action_label": "卖出"}

    # genuine agreement is unchanged
    assert build_action_fields(
        operation_advice="买入",
        explicit_action="buy",
        report_language="zh",
    ) == {"action": "buy", "action_label": "买入"}


def test_normalize_never_prefix_is_recognized_negation() -> None:
    assert normalize_decision_action("Never buy now.") == "avoid"
    assert normalize_decision_action("never buy") == "avoid"
    assert normalize_decision_action("Never sell into strength.") == "hold"


def test_resolve_keeps_explicit_strength_when_both_sides_bullish() -> None:
    """Issue #172 second review: an already-valid explicit action keeps its
    own strength when the advice is also bullish; only real contradictions
    take the conservative precedence."""
    assert (
        resolve_public_decision_action(
            operation_advice="买入", explicit_action="add"
        )
        == "add"
    )
    assert (
        resolve_public_decision_action(
            operation_advice="强烈买入", explicit_action="add"
        )
        == "add"
    )
    assert (
        resolve_public_decision_action(
            operation_advice="加仓", explicit_action="buy"
        )
        == "buy"
    )
    assert (
        resolve_public_decision_action(
            operation_advice="accumulate on pullbacks", explicit_action="buy"
        )
        == "buy"
    )
    # real bull/non-bull contradiction keeps the conservative precedence
    assert (
        resolve_public_decision_action(
            operation_advice="Not a strong buy. Keep exposure low.",
            explicit_action="add",
        )
        == "avoid"
    )
    assert (
        resolve_public_decision_action(
            operation_advice="建议买入", explicit_action="sell"
        )
        == "sell"
    )


def test_normalize_accepts_curly_apostrophe_negation() -> None:
    """Issue #172 second review: the shared action parsing boundary accepts
    the English curly apostrophe form the guardrail already handles."""
    assert normalize_decision_action("Don’t buy now.") == "avoid"
    assert normalize_decision_action("don’t add on strength") == "hold"
    assert normalize_decision_action("Don’t sell into strength.") == "hold"
