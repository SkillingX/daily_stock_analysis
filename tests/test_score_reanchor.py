# -*- coding: utf-8 -*-
"""PR #189：score_reanchor 结构化 MA 信号的标量提取契约。

真实模型 JSON（688981, 2026-12-17）中 ``dashboard.data_perspective.trend_status``
是对象，``is_bullish`` 是标量布尔。旧的 dict-only 读取把标量值丢弃，
权重最大（±30）的 MA 项被静默忽略。本文件锁定标量三种输入的提取语义：

- ``true``（或可判定多头文本）→ +30；
- ``false`` 且 ``ma_alignment`` 明确偏空 → -30（确认空头证据）；
- ``false`` 但无偏空佐证 → 中性不加不减（另一生产方对任何"非多头"都写 false）。

权重与其余因子语义不变。
"""

from __future__ import annotations

import unittest
from typing import Any, Dict, Optional

try:
    import litellm  # noqa: F401
except ModuleNotFoundError:
    from tests.litellm_stub import ensure_litellm_stub

    ensure_litellm_stub()

from src.services.score_reanchor import extract_reanchor_inputs, reanchor_score

_BEARISH_ALIGNMENT = "空头排列：MA5(120.04)<MA10(124.32)<MA20(125.92)"
_NEUTRAL_ALIGNMENT = "均线横盘缠绕，方向不明"


def _raw_with_trend_status(trend_status: Any) -> Dict[str, Any]:
    """构造只含 MA 因子的最小模型 JSON（与 prompt schema 同形）。"""
    return {
        "dashboard": {
            "data_perspective": {"trend_status": trend_status},
        }
    }


def _ma_adjustment(adjustments: list) -> Optional[Dict[str, Any]]:
    for adjustment in adjustments:
        if adjustment.get("factor") == "ma_alignment":
            return adjustment
    return None


class ScalarTrendStatusExtractionTestCase(unittest.TestCase):
    """trend_status.is_bullish 标量语义。"""

    def test_scalar_false_with_bearish_alignment_confirms_minus_30(self) -> None:
        raw = _raw_with_trend_status(
            {"ma_alignment": _BEARISH_ALIGNMENT, "is_bullish": False, "trend_score": 25}
        )
        factors = extract_reanchor_inputs(raw)
        self.assertIs(factors["is_bullish"], False)
        score, _, log = reanchor_score(raw, factors)
        self.assertEqual(score, 20)
        self.assertEqual(
            _ma_adjustment(log["adjustments"]),
            {"factor": "ma_alignment", "value": False, "delta": -30},
        )

    def test_scalar_false_without_bearish_evidence_stays_neutral(self) -> None:
        """无明确偏空佐证的 false 是"非多头"，不导入推断出的空头事实。"""
        for alignment in (_NEUTRAL_ALIGNMENT, None):
            with self.subTest(alignment=alignment):
                trend_status = {"is_bullish": False}
                if alignment is not None:
                    trend_status["ma_alignment"] = alignment
                raw = _raw_with_trend_status(trend_status)
                factors = extract_reanchor_inputs(raw)
                self.assertIsNone(factors["is_bullish"])
                score, _, log = reanchor_score(raw, factors)
                self.assertEqual(score, 50)
                self.assertIsNone(_ma_adjustment(log["adjustments"]))

    def test_scalar_true_keeps_plus_30(self) -> None:
        raw = _raw_with_trend_status(
            {"ma_alignment": "多头排列：MA5>MA10>MA20", "is_bullish": True, "trend_score": 80}
        )
        factors = extract_reanchor_inputs(raw)
        self.assertIs(factors["is_bullish"], True)
        score, _, log = reanchor_score(raw, factors)
        self.assertEqual(score, 80)
        self.assertEqual(
            _ma_adjustment(log["adjustments"]),
            {"factor": "ma_alignment", "value": True, "delta": 30},
        )

    def test_missing_is_bullish_stays_neutral(self) -> None:
        raw = _raw_with_trend_status({"ma_alignment": _NEUTRAL_ALIGNMENT})
        factors = extract_reanchor_inputs(raw)
        self.assertIsNone(factors["is_bullish"])
        score, _, _ = reanchor_score(raw, factors)
        self.assertEqual(score, 50)

    def test_string_false_with_bearish_alignment_coerces_to_minus_30(self) -> None:
        raw = _raw_with_trend_status(
            {"ma_alignment": _BEARISH_ALIGNMENT, "is_bullish": "false"}
        )
        factors = extract_reanchor_inputs(raw)
        self.assertIs(factors["is_bullish"], False)
        score, _, _ = reanchor_score(raw, factors)
        self.assertEqual(score, 20)

    def test_negated_or_undecided_bearish_wording_stays_neutral(self) -> None:
        """否定/未定表述不是确认空头证据（裸规范词或规范词+结构分隔符，不做
        宽泛文本推断）。"""
        for alignment in (
            "非空头排列",
            "尚未形成空头排列，等待确认",
            "空头排列尚未确认",
            "空头排列（尚未确认）",
            "bearish alignment not confirmed",
            "bearish alignment (not yet confirmed)",
        ):
            with self.subTest(alignment=alignment):
                raw = _raw_with_trend_status(
                    {"ma_alignment": alignment, "is_bullish": False}
                )
                factors = extract_reanchor_inputs(raw)
                self.assertIsNone(factors["is_bullish"])
                score, _, log = reanchor_score(raw, factors)
                self.assertEqual(score, 50)
                self.assertIsNone(_ma_adjustment(log["adjustments"]))

    def test_canonical_bearish_forms_confirm_minus_30(self) -> None:
        for alignment in (
            "空头排列：MA5(120.04)<MA10(124.32)<MA20(125.92)",
            "空头",
            "bearish: MA5<MA10<MA20",
            "bearish alignment: MA5 below MA20",
            "空头排列（MA5<MA10<MA20）",
        ):
            with self.subTest(alignment=alignment):
                raw = _raw_with_trend_status(
                    {"ma_alignment": alignment, "is_bullish": False}
                )
                factors = extract_reanchor_inputs(raw)
                self.assertIs(factors["is_bullish"], False)
                score, _, _ = reanchor_score(raw, factors)
                self.assertEqual(score, 20)

    def test_conflicting_true_with_explicit_bearish_stays_neutral(self) -> None:
        """标量 true 与明确偏空排列互相矛盾：不可解析为确认多头，保持中性。"""
        raw = _raw_with_trend_status(
            {"ma_alignment": _BEARISH_ALIGNMENT, "is_bullish": True}
        )
        factors = extract_reanchor_inputs(raw)
        self.assertIsNone(factors["is_bullish"])
        score, _, log = reanchor_score(raw, factors)
        self.assertEqual(score, 50)
        self.assertIsNone(_ma_adjustment(log["adjustments"]))

    def test_conflicting_true_with_explicit_neutral_stays_neutral(self) -> None:
        """标量 true 与规范中性/缠绕/横盘标注同样矛盾：未解析，保持中性。"""
        for alignment in ("缠绕", "横盘", "横盘：等待方向", "中性", "sideways", "neutral"):
            with self.subTest(alignment=alignment):
                raw = _raw_with_trend_status(
                    {"ma_alignment": alignment, "is_bullish": True}
                )
                factors = extract_reanchor_inputs(raw)
                self.assertIsNone(factors["is_bullish"])
                score, _, _ = reanchor_score(raw, factors)
                self.assertEqual(score, 50)

    def test_bare_true_without_contrary_label_stays_bullish(self) -> None:
        raw = _raw_with_trend_status({"is_bullish": True})
        factors = extract_reanchor_inputs(raw)
        self.assertIs(factors["is_bullish"], True)
        score, _, _ = reanchor_score(raw, factors)
        self.assertEqual(score, 80)

    def test_true_with_bullish_alignment_keeps_plus_30(self) -> None:
        raw = _raw_with_trend_status(
            {"ma_alignment": "多头排列：MA5>MA10>MA20", "is_bullish": True}
        )
        factors = extract_reanchor_inputs(raw)
        self.assertIs(factors["is_bullish"], True)
        score, _, _ = reanchor_score(raw, factors)
        self.assertEqual(score, 80)

    def test_volume_interplay_uses_confirmed_trend_context(self) -> None:
        """缩量在确认空头下计 -20，未知趋势下保持中性（既有分类规则不变）。"""
        bearish_raw = {
            "dashboard": {
                "data_perspective": {
                    "trend_status": {
                        "ma_alignment": _BEARISH_ALIGNMENT,
                        "is_bullish": False,
                    },
                    "volume_analysis": {"volume_status": "缩量"},
                }
            }
        }
        factors = extract_reanchor_inputs(bearish_raw)
        self.assertIs(factors["volume_supports_trend"], False)

        neutral_raw = {
            "dashboard": {
                "data_perspective": {
                    "trend_status": {"is_bullish": False},
                    "volume_analysis": {"volume_status": "缩量"},
                }
            }
        }
        factors = extract_reanchor_inputs(neutral_raw)
        self.assertIsNone(factors["volume_supports_trend"])


if __name__ == "__main__":
    unittest.main()
