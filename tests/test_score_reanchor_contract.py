# -*- coding: utf-8 -*-
"""score_reanchor MA 信号资格判定的 Layer 2 契约测试（PR #189）。

工作流选定（``.github/workflows/type-safety.yml``，``ICONTRACT_SLOW=true``）：
覆盖 ``src/services/score_reanchor.py::resolve_ma_alignment_signal`` 的跨字段
结果保证——标量 ``is_bullish`` 与文本 ``ma_alignment`` 两个独立上报因子一致
才构成确认信号；确认空头当且仅当 false + 明确偏空；确认多头当且仅当
true 且无偏空/中性矛盾；结果恒为三值（True/False/None），任何输入组合
不得产出越界值或导入推断出的金融事实。
"""

import pytest

from src.services.score_reanchor import resolve_ma_alignment_signal

_BEARISH_ALIGNMENT = "空头排列：MA5(120.04)<MA10(124.32)<MA20(125.92)"
_BULLISH_ALIGNMENT = "多头排列：MA5>MA10>MA20"


class TestResolveMaAlignmentSignalContract:
    def test_result_is_always_three_valued(self):
        """任意输入组合的结果都在 {True, False, None} 内（icontract @ensure）。"""
        for is_bullish in (True, False, None):
            for alignment in (
                _BEARISH_ALIGNMENT,
                _BULLISH_ALIGNMENT,
                "缠绕",
                "横盘整理",
                "非空头排列",
                "空头排列尚未确认",
                "bearish alignment not confirmed",
                None,
                123,
            ):
                result = resolve_ma_alignment_signal(is_bullish, alignment)
                assert result in (True, False, None)

    def test_affirmative_bearish_iff_false_with_explicit_bearish(self):
        """确认空头 ⇔ 标量 false 且偏空标注带肯定性 MA 证据（或裸规范词）。"""
        assert resolve_ma_alignment_signal(False, _BEARISH_ALIGNMENT) is False
        assert resolve_ma_alignment_signal(False, "空头") is False
        assert resolve_ma_alignment_signal(False, "bearish: MA5<MA20") is False
        assert resolve_ma_alignment_signal(False, "bearish") is False
        assert resolve_ma_alignment_signal(False, "空头排列（MA5<MA10）") is False
        # false 但无偏空佐证（另一生产方对任何"非多头"写 false）→ 中性。
        assert resolve_ma_alignment_signal(False, None) is None
        assert resolve_ma_alignment_signal(False, "非空头排列") is None
        assert resolve_ma_alignment_signal(False, "空头排列尚未确认") is None
        assert resolve_ma_alignment_signal(False, "空头排列（尚未确认）") is None
        assert (
            resolve_ma_alignment_signal(False, "bearish alignment (not yet confirmed)")
            is None
        )
        assert resolve_ma_alignment_signal(False, "横盘整理") is None

    def test_affirmative_bullish_iff_true_without_contradiction(self):
        """确认多头 ⇔ 标量 true 且无偏空/中性矛盾标注。"""
        assert resolve_ma_alignment_signal(True, _BULLISH_ALIGNMENT) is True
        assert resolve_ma_alignment_signal(True, None) is True
        # true + 明确偏空 / 显式中性（缠绕、横盘、sideways）→ 未解析。
        assert resolve_ma_alignment_signal(True, _BEARISH_ALIGNMENT) is None
        assert resolve_ma_alignment_signal(True, "缠绕") is None
        assert resolve_ma_alignment_signal(True, "横盘：等待方向") is None
        assert resolve_ma_alignment_signal(True, "sideways") is None

    def test_unknown_scalar_is_neutral(self):
        assert resolve_ma_alignment_signal(None, _BEARISH_ALIGNMENT) is None
        assert resolve_ma_alignment_signal(None, None) is None

    def test_icontract_ensures_are_attached(self):
        """判定函数携带 Layer 2 @ensure（沿用既有契约测试的检查方式）。"""
        assert getattr(resolve_ma_alignment_signal, "__postconditions__", None)


@pytest.mark.parametrize(
    "is_bullish, alignment, expected",
    [
        (True, _BULLISH_ALIGNMENT, True),
        (True, None, True),
        (True, _BEARISH_ALIGNMENT, None),
        (True, "缠绕", None),
        (False, _BEARISH_ALIGNMENT, False),
        (False, "空头", False),
        (False, "空头排列尚未确认", None),
        (False, None, None),
        (None, _BEARISH_ALIGNMENT, None),
    ],
)
def test_signal_decision_table(is_bullish, alignment, expected):
    assert resolve_ma_alignment_signal(is_bullish, alignment) is expected
