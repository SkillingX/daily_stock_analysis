# -*- coding: utf-8 -*-
"""内置选股引擎契约测试：验证量化核心的 icontract 不变式真实生效。"""

import os
import sys
import unittest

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
                "pe_ratio": 10.0,
                "pb_ratio": 1.0,
                "volume_ratio": 1.2,
                "turnover_rate": 2.0,
                "industry": "银行",
            }
        ]
    )


class BuiltinScreeningEngineContractTest(unittest.TestCase):
    def test_require_max_results_must_be_positive(self) -> None:
        with self.assertRaises(ViolationError):
            builtin_engine.run_screen(
                _snapshot_frame(),
                max_results=0,
                snapshot_source="akshare_em",
                snapshot_as_of="2026-12-18T10:30:00+08:00",
                snapshot_phase="intraday",
                session_date="2026-12-18",
            )

    def test_require_snapshot_must_not_be_none(self) -> None:
        with self.assertRaises(ViolationError):
            builtin_engine.run_screen(
                None,
                max_results=5,
                snapshot_source="akshare_em",
                snapshot_as_of="2026-12-18T10:30:00+08:00",
                snapshot_phase="intraday",
                session_date="2026-12-18",
            )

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
                    "pe_ratio": 9.0 + index * 0.1,
                    "pb_ratio": 1.0,
                    "volume_ratio": 1.2,
                    "turnover_rate": 2.0,
                    "industry": "银行",
                }
            )
        result = builtin_engine.run_screen(
            pd.DataFrame(rows),
            max_results=3,
            snapshot_source="akshare_em",
            snapshot_as_of="2026-12-18T10:30:00+08:00",
            snapshot_phase="intraday",
            session_date="2026-12-18",
        )
        self.assertEqual(3, len(result["candidates"]))
        for candidate in result["candidates"]:
            self.assertTrue(0.0 <= candidate["screen_score"] <= 100.0)
            self.assertTrue(0.0 <= candidate["final_score"] <= 100.0)

    def test_ensure_hard_filter_pass_implies_field_present(self) -> None:
        row = pd.Series({"price": 10.0})
        self.assertTrue(
            builtin_engine._passes_numeric_filter(row, "price", min_value=3, max_value=80)
        )


if __name__ == "__main__":
    unittest.main()
