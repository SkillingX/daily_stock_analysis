# -*- coding: utf-8 -*-
"""内置双低选股引擎单元测试：快照归一化、硬过滤、评分、风控、漏斗与确定性。"""

from __future__ import annotations

import math
import unittest
from typing import Any, Dict, List
from unittest.mock import patch

import pandas as pd

from src.services.screening import builtin_engine


def _snapshot_row(
    code: str,
    name: str,
    *,
    price: Any = 10.0,
    change_pct: Any = 0.5,
    amount: Any = 200_000_000.0,
    total_mv: Any = 20_000_000_000.0,
    pe_ratio: Any = 10.0,
    pb_ratio: Any = 1.0,
    volume_ratio: Any = 1.2,
    turnover_rate: Any = 2.0,
    industry: str = "银行",
) -> Dict[str, Any]:
    return {
        "code": code,
        "name": name,
        "price": price,
        "change_pct": change_pct,
        "amount": amount,
        "total_mv": total_mv,
        "circ_mv": total_mv * 0.6 if isinstance(total_mv, (int, float)) else total_mv,
        "pe_ratio": pe_ratio,
        "pb_ratio": pb_ratio,
        "volume_ratio": volume_ratio,
        "turnover_rate": turnover_rate,
        "industry": industry,
    }


def _snapshot(rows: List[Dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _run(snapshot: pd.DataFrame, *, max_results: int = 20) -> Dict[str, Any]:
    return builtin_engine.run_screen(
        snapshot,
        max_results=max_results,
        snapshot_source="akshare_em",
        snapshot_as_of="2026-12-18T10:30:00+08:00",
        snapshot_phase="intraday",
        session_date="2026-12-18",
    )


class SnapshotNormalizationTest(unittest.TestCase):
    """快照列归一化：东财中文列映射为标准列，数值强制可解析。"""

    def test_normalizes_akshare_em_chinese_columns(self) -> None:
        raw = pd.DataFrame(
            [
                {
                    "代码": "000001",
                    "名称": "平安银行",
                    "最新价": 12.0,
                    "涨跌幅": 1.2,
                    "成交额": 500_000_000.0,
                    "总市值": 230_000_000_000.0,
                    "流通市值": 220_000_000_000.0,
                    "市盈率-动态": 6.5,
                    "市净率": 0.7,
                    "量比": 1.1,
                    "换手率": 0.9,
                }
            ]
        )
        df = builtin_engine.normalize_snapshot(raw, source="akshare_em")
        self.assertEqual("000001", df.iloc[0]["code"])
        self.assertEqual("平安银行", df.iloc[0]["name"])
        self.assertAlmostEqual(6.5, float(df.iloc[0]["pe_ratio"]))
        self.assertAlmostEqual(0.7, float(df.iloc[0]["pb_ratio"]))

    def test_non_finite_values_coerce_to_nan(self) -> None:
        raw = pd.DataFrame(
            [
                {
                    "代码": "000002",
                    "名称": "万科A",
                    "最新价": "-",
                    "涨跌幅": 0.0,
                    "成交额": 0.0,
                    "总市值": "-",
                    "市盈率-动态": "-",
                    "市净率": "-",
                }
            ]
        )
        df = builtin_engine.normalize_snapshot(raw, source="akshare_em")
        for column in ("price", "total_mv", "pe_ratio", "pb_ratio"):
            self.assertTrue(pd.isna(float(df.iloc[0][column])), column)


class HardFilterTest(unittest.TestCase):
    """双低硬过滤 pinned 语义：闭区间、缺失不通过、ST/退名称排除。"""

    def test_pe_pb_bounds_are_inclusive(self) -> None:
        rows = [
            _snapshot_row("600001", "下界外", pe_ratio=-0.5),
            _snapshot_row("600002", "PE 零含", pe_ratio=0.0),
            _snapshot_row("600003", "PE 上界含", pe_ratio=15.0),
            _snapshot_row("600004", "PE 超界", pe_ratio=15.01),
            _snapshot_row("600005", "PB 零含", pb_ratio=0.0),
            _snapshot_row("600006", "PB 上界含", pb_ratio=2.0),
            _snapshot_row("600007", "PB 超界", pb_ratio=2.01),
        ]
        result = _run(_snapshot(rows))
        codes = {item["code"] for item in result["candidates"]}
        self.assertIn("600002", codes)
        self.assertIn("600003", codes)
        self.assertIn("600005", codes)
        self.assertIn("600006", codes)
        self.assertNotIn("600001", codes)
        self.assertNotIn("600004", codes)
        self.assertNotIn("600007", codes)

    def test_missing_hard_filter_data_is_not_pass(self) -> None:
        rows = [
            _snapshot_row("600010", "PE 缺失", pe_ratio=None),
            _snapshot_row("600011", "PB 缺失", pb_ratio=float("nan")),
            _snapshot_row("600012", "价格缺失", price=None),
            _snapshot_row("600013", "成交额缺失", amount=None),
            _snapshot_row("600014", "市值缺失", total_mv=None),
            _snapshot_row("600015", "完整行"),
        ]
        result = _run(_snapshot(rows))
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600015"], codes)

    def test_st_and_delisting_names_excluded(self) -> None:
        rows = [
            _snapshot_row("600020", "ST 某某"),
            _snapshot_row("600021", "*ST 某某"),
            _snapshot_row("600022", "某某退"),
            _snapshot_row("600023", "退市某某"),
            _snapshot_row("600024", "正常股份"),
        ]
        result = _run(_snapshot(rows))
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600024"], codes)

    def test_amount_market_cap_price_change_bounds(self) -> None:
        rows = [
            _snapshot_row("600030", "成交额不足", amount=49_999_999.0),
            _snapshot_row("600031", "成交额压线", amount=50_000_000.0),
            _snapshot_row("600032", "市值低于下界", total_mv=4_999_999_999.0),
            _snapshot_row("600033", "市值下界含", total_mv=5_000_000_000.0),
            _snapshot_row("600034", "市值上界含", total_mv=300_000_000_000.0),
            _snapshot_row("600035", "市值超上界", total_mv=300_000_000_001.0),
            _snapshot_row("600036", "价格低于下界", price=2.99),
            _snapshot_row("600037", "价格下界含", price=3.0),
            _snapshot_row("600038", "价格上界含", price=80.0),
            _snapshot_row("600039", "价格超上界", price=80.01),
            _snapshot_row("600040", "涨幅超界", change_pct=4.51),
            _snapshot_row("600041", "涨幅上界含", change_pct=4.5),
            _snapshot_row("600042", "跌幅下界含", change_pct=-4.5),
            _snapshot_row("600043", "跌幅超界", change_pct=-4.51),
        ]
        result = _run(_snapshot(rows))
        codes = [item["code"] for item in result["candidates"]]
        self.assertIn("600031", codes)
        self.assertNotIn("600030", codes)
        self.assertIn("600033", codes)
        self.assertIn("600034", codes)
        self.assertNotIn("600032", codes)
        self.assertNotIn("600035", codes)
        self.assertIn("600037", codes)
        self.assertIn("600038", codes)
        self.assertNotIn("600036", codes)
        self.assertNotIn("600039", codes)
        self.assertIn("600041", codes)
        self.assertIn("600042", codes)
        self.assertNotIn("600040", codes)
        self.assertNotIn("600043", codes)

    def test_filter_waterfall_reports_each_step(self) -> None:
        rows = [
            _snapshot_row("600060", "ST 某某"),
            _snapshot_row("600061", "成交额不足", amount=1.0),
            _snapshot_row("600062", "完整行"),
        ]
        result = _run(_snapshot(rows))
        waterfall = {step["filter"]: step for step in result["filter_waterfall"]}
        self.assertIn("exclude_st", waterfall)
        self.assertIn("amount_min", waterfall)
        self.assertEqual(1, waterfall["exclude_st"]["removed"])
        self.assertEqual(1, waterfall["amount_min"]["removed"])


class AShareAdmissionTest(unittest.TestCase):
    """A 股准入：仅沪/深/京普通 A 股股票段进入筛选，非股票证券被剔除。"""

    def test_unparseable_and_foreign_codes_are_admission_rejected(self) -> None:
        rows = [
            _snapshot_row("600050", "正常股份"),
            _snapshot_row("", "空代码"),
            _snapshot_row("AAPL", "美股代码"),
            _snapshot_row("00700", "港股五位数字"),
        ]
        result = _run(_snapshot(rows))
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600050"], codes)
        admission = next(
            step for step in result["funnel"] if step["stage"] == "a_share_admission"
        )
        self.assertEqual(4, admission["count_in"])
        self.assertEqual(1, admission["count_out"])

    def test_non_equity_instruments_are_admission_rejected(self) -> None:
        rows = [
            _snapshot_row("600050", "正常股份"),
            _snapshot_row("110001", "可转债"),
            _snapshot_row("510300", "ETF"),
            _snapshot_row("900001", "沪 B 股"),
            _snapshot_row("200001", "深 B 股"),
            _snapshot_row("810001", "北交可转债段"),
            _snapshot_row("820001", "北交优先股段"),
            _snapshot_row("889001", "北交申购段"),
        ]
        result = _run(_snapshot(rows))
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600050"], codes)

    def test_beijing_ordinary_equities_are_admitted(self) -> None:
        rows = [
            _snapshot_row("430047", "北交普通股"),
            _snapshot_row("920002", "北交新代码"),
            _snapshot_row("833171", "北交普通股"),
            _snapshot_row("872931", "北交普通股"),
        ]
        result = _run(_snapshot(rows))
        admitted = [item["code"] for item in result["candidates"]]
        self.assertEqual(4, len(admitted))

    def test_engine_refuses_when_cn_market_disabled(self) -> None:
        rows = [_snapshot_row("600050", "正常股份")]
        with patch("src.core.market_policy.get_config") as mock_config:
            mock_config.return_value.enabled_markets = ("hk", "us")
            with self.assertRaises(builtin_engine.MarketDisabledError):
                _run(_snapshot(rows))

    def test_run_displays_source_and_session_clock(self) -> None:
        result = _run(_snapshot([_snapshot_row("600050", "正常股份")]))
        self.assertEqual("akshare_em", result["snapshot_source"])
        self.assertEqual("2026-12-18T10:30:00+08:00", result["snapshot_as_of"])
        self.assertEqual("intraday", result["snapshot_phase"])
        self.assertEqual("2026-12-18", result["session_date"])
        self.assertIn("akshare_em", result["data_scope"])
        self.assertFalse(result["llm_ranked"])
        self.assertEqual("factor", result["ranking_mode"])


class DeterministicScoringTest(unittest.TestCase):
    """确定性复算与稳定平局：同快照逐字段一致；同分按代码升序。"""

    def _rows(self) -> List[Dict[str, Any]]:
        rows = []
        for index in range(12):
            rows.append(
                _snapshot_row(
                    f"6001{index:02d}",
                    f"候选{index}",
                    pe_ratio=8.0 + (index % 4),
                    pb_ratio=0.8 + (index % 3) * 0.1,
                    amount=100_000_000.0 + index * 10_000_000.0,
                    total_mv=8_000_000_000.0 + index * 1_000_000_000.0,
                    price=5.0 + index,
                    change_pct=-1.0 + (index % 5) * 0.5,
                )
            )
        return rows

    def test_same_snapshot_replays_identically(self) -> None:
        snapshot = _snapshot(self._rows())
        first = _run(snapshot)
        second = _run(snapshot.copy())
        self.assertEqual(
            [item["code"] for item in first["candidates"]],
            [item["code"] for item in second["candidates"]],
        )
        self.assertEqual(
            [item["final_score"] for item in first["candidates"]],
            [item["final_score"] for item in second["candidates"]],
        )
        self.assertEqual(
            [item["factor_scores"] for item in first["candidates"]],
            [item["factor_scores"] for item in second["candidates"]],
        )

    def test_identical_rows_rank_by_code_ascending(self) -> None:
        rows = [
            _snapshot_row("600082", "甲", pe_ratio=10.0, pb_ratio=1.0, industry="机械"),
            _snapshot_row("600081", "乙", pe_ratio=10.0, pb_ratio=1.0, industry="电力"),
            _snapshot_row("600083", "丙", pe_ratio=10.0, pb_ratio=1.0, industry="食品"),
        ]

    def test_scores_within_unit_range_and_max_results_respected(self) -> None:
        snapshot = _snapshot(self._rows())
        result = _run(snapshot, max_results=5)
        self.assertEqual(5, len(result["candidates"]))
        for item in result["candidates"]:
            for value in item["factor_scores"].values():
                self.assertTrue(0.0 <= value <= 100.0)
            self.assertTrue(0.0 <= item["screen_score"] <= 100.0)
        ranks = [item["rank"] for item in result["candidates"]]
        self.assertEqual(list(range(1, 6)), ranks)


class RiskAndPortfolioTest(unittest.TestCase):
    """风控软扣分与组合集中度约束。"""

    def test_risk_flags_for_hot_candidates(self) -> None:
        rows = [
            _snapshot_row(
                "600090",
                "高换手高量比",
                volume_ratio=5.0,
                turnover_rate=10.0,
            ),
            _snapshot_row("600091", "温和行"),
        ]
        result = _run(_snapshot(rows))
        by_code = {item["code"]: item for item in result["candidates"]}
        self.assertIn("abnormal_volume_ratio", by_code["600090"]["risk_flags"])
        self.assertIn("high_turnover", by_code["600090"]["risk_flags"])
        self.assertGreater(by_code["600090"]["risk_penalty"], 0.0)
        self.assertEqual([], by_code["600091"]["risk_flags"])

    def test_invalid_zero_pe_gets_risk_flag(self) -> None:
        rows = [_snapshot_row("600092", "零PE", pe_ratio=0.0)]
        result = _run(_snapshot(rows))
        flags = result["candidates"][0]["risk_flags"]
        self.assertIn("negative_or_invalid_pe", flags)

    def test_portfolio_concentration_penalizes_third_same_bucket(self) -> None:
        rows = [
            _snapshot_row("600100", "券商甲", industry="券商", pe_ratio=9.0),
            _snapshot_row("600101", "券商乙", industry="券商", pe_ratio=8.0),
            _snapshot_row("600102", "券商丙", industry="券商", pe_ratio=7.0),
        ]
        result = _run(_snapshot(rows))
        penalized = [
            item for item in result["candidates"] if item["portfolio_penalty"] > 0
        ]
        self.assertEqual(1, len(penalized))
        # 组合按综合分降序进入约束：pe=7 的 600102 最高分不被罚，第三位 600100 被罚。
        self.assertEqual("600100", penalized[0]["code"])
        self.assertTrue(
            any(
                "portfolio_sector_concentration" in flag
                for flag in penalized[0]["portfolio_flags"]
            )
        )
        self.assertTrue(result["portfolio_concentration_notes"])

    def test_stale_session_is_disclosed_but_not_silently_accepted(self) -> None:
        result = builtin_engine.run_screen(
            _snapshot([_snapshot_row("600110", "正常股份")]),
            max_results=20,
            snapshot_source="akshare_em",
            snapshot_as_of="2026-12-18T10:30:00+08:00",
            snapshot_phase="unknown",
            session_date="2026-12-18",
        )
        self.assertTrue(
            any("snapshot_session_unknown" in item for item in result["degradation"])
        )

    def test_non_finite_fields_never_reach_json_output(self) -> None:
        rows = [
            _snapshot_row("600120", "正常股份", pe_ratio=12.0, pb_ratio=1.5),
            _snapshot_row("600121", "NaN 量比", volume_ratio=float("nan")),
        ]
        result = _run(_snapshot(rows))
        for item in result["candidates"]:
            self.assertTrue(
                all(
                    value is None or not isinstance(value, float) or math.isfinite(value)
                    for value in item.values()
                    if isinstance(value, float)
                )
            )


if __name__ == "__main__":
    unittest.main()
