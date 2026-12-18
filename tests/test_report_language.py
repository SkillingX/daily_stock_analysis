# -*- coding: utf-8 -*-
"""Unit tests for report language helpers."""

import unittest

from src.report_language import (
    get_bias_status_emoji,
    get_localized_stock_name,
    get_sentiment_label,
    get_signal_level,
    infer_decision_type_from_advice,
    localize_trend_prediction,
    localize_bias_status,
)


class ReportLanguageTestCase(unittest.TestCase):
    def test_get_signal_level_handles_compound_sell_advice(self) -> None:
        signal_text, emoji, signal_tag = get_signal_level("卖出/观望", 60, "zh")

        self.assertEqual(signal_text, "卖出")
        self.assertEqual(emoji, "🔴")
        self.assertEqual(signal_tag, "sell")

    def test_get_signal_level_handles_compound_buy_advice_in_english(self) -> None:
        signal_text, emoji, signal_tag = get_signal_level("Buy / Watch", 40, "en")

        self.assertEqual(signal_text, "Buy")
        self.assertEqual(emoji, "🟢")
        self.assertEqual(signal_tag, "buy")

    def test_get_signal_level_never_derives_buy_from_negated_advice_score(self) -> None:
        """Issue #172: a negated non-buy phrase must not be re-badged as Buy
        from its score, with or without a structured action."""
        signal_text, emoji, signal_tag = get_signal_level(
            "Do not buy now. Wait for confirmation.", 65, "en"
        )
        self.assertEqual((signal_text, emoji, signal_tag), ("Avoid", "⚪", "avoid"))

        signal_text, emoji, signal_tag = get_signal_level(
            "Do not buy now. Wait for confirmation.", 65, "en", action="watch"
        )
        self.assertEqual((signal_text, emoji, signal_tag), ("Watch", "⚪", "watch"))

        signal_text, emoji, signal_tag = get_signal_level(
            "Do not buy now. Wait for confirmation.", 65, "en", action="buy"
        )
        self.assertEqual((signal_text, emoji, signal_tag), ("Avoid", "⚪", "avoid"))

        signal_text, emoji, signal_tag = get_signal_level(
            "Not a strong buy. Keep exposure low.", 65, "en"
        )
        self.assertEqual((signal_text, emoji, signal_tag), ("Avoid", "⚪", "avoid"))

    def test_get_signal_level_contrasts_stale_payload_directions(self) -> None:
        """Issue #172: contradictory advice/action pairs never badge Buy, while
        agreeing positive payloads keep their canonical strength."""
        # Compass final sell over an older positive advice string: never Buy.
        signal_text, emoji, signal_tag = get_signal_level(
            "建议买入", 60, "zh", action="sell"
        )
        self.assertEqual((signal_text, emoji, signal_tag), ("卖出", "🔴", "sell"))

        # Agreed positive payload keeps the canonical strong-buy label.
        signal_text, emoji, signal_tag = get_signal_level(
            "强烈买入", 85, "zh", action="buy"
        )
        self.assertEqual(
            (signal_text, emoji, signal_tag), ("强烈买入", "💚", "strong_buy")
        )

        # Final structured watch wins over stale positive advice text.
        signal_text, emoji, signal_tag = get_signal_level(
            "买入", 40, "zh", action="watch"
        )
        self.assertEqual((signal_text, emoji, signal_tag), ("观望", "⚪", "watch"))

    def test_get_signal_level_unstructured_advice_keeps_score_taxonomy(self) -> None:
        """Advice that resolves to no structured action still uses score bands."""
        signal_text, emoji, signal_tag = get_signal_level(
            "基本面稳健，估值合理", 70, "zh"
        )
        self.assertEqual((signal_text, emoji, signal_tag), ("买入", "🟢", "buy"))

    def test_get_emoji_follows_structured_action_for_negated_advice(self) -> None:
        from src.analyzer import AnalysisResult

        result = AnalysisResult(
            code="600900",
            name="长江电力",
            sentiment_score=65,
            trend_prediction="Bullish",
            operation_advice="Do not buy now. Wait for confirmation.",
            decision_type="hold",
            report_language="en",
            action="watch",
            action_label="Watch",
        )
        self.assertEqual(result.get_emoji(), "⚪")

    def test_get_localized_stock_name_replaces_placeholder_for_english(self) -> None:
        self.assertEqual(
            get_localized_stock_name("股票AAPL", "AAPL", "en"),
            "Unnamed Stock",
        )

    def test_get_sentiment_label_preserves_higher_band_thresholds(self) -> None:
        self.assertEqual(get_sentiment_label(80, "en"), "Very Bullish")
        self.assertEqual(get_sentiment_label(60, "en"), "Bullish")
        self.assertEqual(get_sentiment_label(40, "zh"), "中性")
        self.assertEqual(get_sentiment_label(20, "zh"), "悲观")

    def test_localize_trend_prediction_preserves_fine_grain_zh_states(self) -> None:
        self.assertEqual(localize_trend_prediction("多头排列", "zh"), "多头排列")
        self.assertEqual(localize_trend_prediction("弱势空头", "zh"), "弱势空头")

    def test_localize_trend_prediction_still_translates_english_input_for_zh(self) -> None:
        self.assertEqual(localize_trend_prediction("bullish", "zh"), "看多")
        self.assertEqual(localize_trend_prediction("very bearish", "zh"), "强烈看空")

    def test_bias_status_helpers_support_english_values(self) -> None:
        self.assertEqual(localize_bias_status("Safe", "en"), "Safe")
        self.assertEqual(localize_bias_status("警戒", "en"), "Caution")
        self.assertEqual(get_bias_status_emoji("Safe"), "✅")
        self.assertEqual(get_bias_status_emoji("Caution"), "⚠️")

    def test_infer_decision_type_from_advice_matches_chinese_phrases(self) -> None:
        self.assertEqual(infer_decision_type_from_advice("建议买入"), "buy")
        self.assertEqual(infer_decision_type_from_advice("建议持有"), "hold")
        self.assertEqual(infer_decision_type_from_advice("建议减仓"), "sell")
        self.assertEqual(infer_decision_type_from_advice("继续持有"), "hold")
        self.assertEqual(infer_decision_type_from_advice("建议洗盘观察"), "hold")
        self.assertEqual(infer_decision_type_from_advice("洗盘观察", default=""), "hold")
        self.assertEqual(infer_decision_type_from_advice("观察", default=""), "hold")
        self.assertEqual(infer_decision_type_from_advice("不建议买入"), "hold")
        self.assertEqual(
            infer_decision_type_from_advice("当前不跌破支撑位继续持有"),
            "hold",
        )
        self.assertEqual(
            infer_decision_type_from_advice("不破支撑后仍可持有"),
            "hold",
        )

    def test_get_signal_level_positive_add_keeps_buy_strength(self) -> None:
        """Issue #172 review: structured add resolves onto the buy level and
        never demotes canonical Buy advice to a score-band guess."""
        self.assertEqual(
            get_signal_level("加仓", 40, "zh"), ("买入", "🟢", "buy")
        )
        self.assertEqual(
            get_signal_level("Accumulate on pullbacks", 40, "en"),
            ("Buy", "🟢", "buy"),
        )
        self.assertEqual(
            get_signal_level("强烈买入", 85, "zh", action="add"),
            ("强烈买入", "💚", "strong_buy"),
        )
        self.assertEqual(
            get_signal_level("加仓", 40, "zh", action="buy"),
            ("买入", "🟢", "buy"),
        )

    def test_get_signal_level_curly_apostrophe_negation_beats_stale_buy(self) -> None:
        signal_text, emoji, signal_tag = get_signal_level(
            "Don’t buy now. Wait for confirmation.", 65, "en", action="buy"
        )
        self.assertEqual((signal_text, emoji, signal_tag), ("Avoid", "⚪", "avoid"))


if __name__ == "__main__":
    unittest.main()
