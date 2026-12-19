# -*- coding: utf-8 -*-
"""内置选股引擎契约测试：验证量化核心的 icontract 不变式真实生效。"""

import os
import sys
import unittest
from typing import Any, Dict, List

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from icontract import ViolationError

import pandas as pd

from src.services.screening import builtin_engine


def _snapshot_frame() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "code": "600001",
                "name": "样本股份",
                "price": 10.0,
                "change_pct": 0.5,
                "amount": 200_000_000.0,
                "total_mv": 20_000_000_000.0,
                "pe_ttm": 10.0,
                "pb_ratio": 1.0,
                "volume_ratio": 1.2,
                "turnover_rate": 2.0,
                "industry": "银行",
                "observed_at": pd.Timestamp("2026-12-18 10:30:00 +08:00"),
            }
        ]
    )


def _run(snapshot: pd.DataFrame, *, max_results: int) -> dict:
    return builtin_engine.run_screen(
        snapshot,
        max_results=max_results,
        snapshot_source="eastmoney_clist",
        snapshot_fetched_at="2026-12-18T10:31:00+08:00",
        now=pd.Timestamp("2026-12-18 10:30:00 +08:00"),
    )


class BuiltinScreeningEngineContractTest(unittest.TestCase):
    def test_require_max_results_must_be_positive(self) -> None:
        with self.assertRaises(ViolationError):
            _run(_snapshot_frame(), max_results=0)

    def test_require_snapshot_must_not_be_none(self) -> None:
        with self.assertRaises(ViolationError):
            _run(None, max_results=5)

    def test_ensure_scores_within_bounds_and_candidates_capped(self) -> None:
        rows = []
        for index in range(10):
            rows.append(
                {
                    "code": f"6002{index:02d}",
                    "name": f"候选{index}",
                    "price": 5.0 + index,
                    "change_pct": 0.5,
                    "amount": 200_000_000.0 + index * 1_000_000,
                    "total_mv": 20_000_000_000.0,
                    "pe_ttm": 9.0 + index * 0.1,
                    "pb_ratio": 1.0,
                    "volume_ratio": 1.2,
                    "turnover_rate": 2.0,
                    "industry": "银行",
                    "observed_at": pd.Timestamp("2026-12-18 10:30:00 +08:00"),
                }
            )
        result = _run(pd.DataFrame(rows), max_results=3)
        self.assertEqual(3, len(result["candidates"]))
        for candidate in result["candidates"]:
            self.assertTrue(0.0 <= candidate["screen_score"] <= 100.0)
            self.assertTrue(0.0 <= candidate["final_score"] <= 100.0)

    def test_ensure_hard_filter_pass_implies_field_present(self) -> None:
        row = pd.Series({"price": 10.0})
        self.assertTrue(
            builtin_engine._passes_numeric_filter(row, "price", min_value=3, max_value=80)
        )


class RerankAdoptedOrderProjectionContractTest(unittest.TestCase):
    """order 投影的 icontract 后置条件真实生效（#187 复审补充）。

    ``_apply_adopted_order`` 成功投影必须保持候选身份与数量、重编连续
    1 起 rank 且模型旗标全真；无效排列（重复码顶替缺失码等）返回 None。
    """

    @staticmethod
    def _candidates() -> List[Dict[str, Any]]:
        return [
            {"rank": 1, "code": "600000", "llm_ranked": False},
            {"rank": 2, "code": "000001", "llm_ranked": False},
            {"rank": 3, "code": "600036", "llm_ranked": False},
        ]

    def test_successful_projection_keeps_identity_ranks_and_flags(self) -> None:
        from src.services.screening import rerank

        ordered = rerank._apply_adopted_order(
            self._candidates(), ["600036", "600000", "000001"]
        )
        assert ordered is not None
        # 后置条件逐项核对：身份与数量、连续 1 起 rank、模型旗标全真。
        self.assertEqual(3, len(ordered))
        self.assertEqual(
            {"600000", "000001", "600036"}, {item["code"] for item in ordered}
        )
        self.assertEqual([1, 2, 3], [item["rank"] for item in ordered])
        self.assertTrue(all(item["llm_ranked"] is True for item in ordered))

    def test_invalid_permutation_returns_none(self) -> None:
        from src.services.screening import rerank

        # None 是无效排列的合同结局：重复码顶替缺失码（长度相等但集合不等）。
        self.assertIsNone(
            rerank._apply_adopted_order(self._candidates(), ["600000", "600000", "000001"])
        )
        # 长度不等（漏报）同样 None。
        self.assertIsNone(rerank._apply_adopted_order(self._candidates(), ["600000"]))


class StrictDailyFrameContractTest(unittest.TestCase):
    """日线严格资格帧的 icontract 不变式真实生效（#194）。

    对抗性输入（矛盾重复、不可能 K 线、畸形截止、迟于 as-of）下，
    ``strict_completed_daily_frame`` 的非空结果必须满足：每行
    low <= min(open, close) <= max(open, close) <= high、日期唯一升序、
    恰好收在 as-of；不可满足时必须返回 None 而不是违例帧。
    """

    @staticmethod
    def _base_frame(rows: int = 30) -> pd.DataFrame:
        dates = pd.bdate_range(end="2026-12-18", periods=rows)
        close = [10.0 + 0.1 * (index % 5) for index in range(rows)]
        return pd.DataFrame(
            {
                "date": dates,
                "open": [value * 0.99 for value in close],
                "high": [value * 1.02 for value in close],
                "low": [value * 0.97 for value in close],
                "close": close,
                "volume": [1_000_000.0] * rows,
            }
        )

    def _assert_invariant_output(self, raw: pd.DataFrame) -> None:
        from src.services.screening.daily_features import (
            strict_completed_daily_frame,
        )

        result = strict_completed_daily_frame(raw, as_of_date="2026-12-18")
        if result is None:
            return
        dates = result["date"]
        self.assertTrue(dates.is_unique)
        self.assertTrue(dates.is_monotonic_increasing)
        self.assertEqual(str(dates.iloc[-1].date()), "2026-12-18")
        for _, row in result.iterrows():
            self.assertLessEqual(row["low"], min(row["open"], row["close"]))
            self.assertLessEqual(max(row["open"], row["close"]), row["high"])

    def test_conflicting_duplicate_session_is_never_emitted(self) -> None:
        frame = self._base_frame()
        conflicting = frame.tail(1).assign(volume=42_000_000.0)
        for ordering in (
            pd.concat([frame.iloc[:-1], conflicting, frame.tail(1)], ignore_index=True),
            pd.concat([frame, conflicting], ignore_index=True),
        ):
            self._assert_invariant_output(ordering)
        # as-of 会话日矛盾 → fail-closed None（窗口不再收在 as-of）。
        from src.services.screening.daily_features import (
            strict_completed_daily_frame,
        )

        self.assertIsNone(
            strict_completed_daily_frame(
                pd.concat([frame, conflicting], ignore_index=True),
                as_of_date="2026-12-18",
            )
        )

    def test_impossible_candle_rows_are_never_emitted(self) -> None:
        from src.services.screening.daily_features import (
            strict_completed_daily_frame,
        )

        frame = self._base_frame()
        final_high_below_body = frame.copy()
        final_high_below_body.loc[final_high_below_body.index[-1], "high"] = 9.0
        self.assertIsNone(
            strict_completed_daily_frame(
                final_high_below_body, as_of_date="2026-12-18"
            )
        )
        mid_low_above_body = frame.copy()
        mid_low_above_body.loc[mid_low_above_body.index[5], "low"] = 99.0
        self._assert_invariant_output(mid_low_above_body)

    def test_malformed_cutoff_and_post_as_of_noise_fail_closed(self) -> None:
        from src.services.screening.daily_features import (
            strict_completed_daily_frame,
        )

        frame = self._base_frame()
        self.assertIsNone(
            strict_completed_daily_frame(frame, as_of_date="not-a-date")
        )
        noisy = pd.concat(
            [
                frame,
                pd.DataFrame(
                    [
                        {
                            "date": pd.Timestamp("2026-12-21"),
                            "open": 99.0,
                            "high": 100.0,
                            "low": 98.0,
                            "close": 99.0,
                            "volume": 9_000_000.0,
                        }
                    ]
                ),
            ],
            ignore_index=True,
        )
        # 迟于 as-of 的行剔除后窗口仍收在 as-of：输出不变式成立。
        self._assert_invariant_output(noisy)
        cleaned = strict_completed_daily_frame(noisy, as_of_date="2026-12-18")
        assert cleaned is not None
        self.assertEqual(len(cleaned), len(frame))


if __name__ == "__main__":
    unittest.main()
