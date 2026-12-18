# -*- coding: utf-8 -*-
"""内置双低选股引擎单元测试：归一化、时钟资格、硬过滤、去重、确定性、风控与披露。"""

from __future__ import annotations

import unittest
from typing import Any, Dict, List, Optional
from unittest.mock import patch

import pandas as pd

from src.services.screening import builtin_engine

_BASE_OBSERVED = pd.Timestamp("2026-12-18 10:30:00 +08:00")


def _snapshot_row(
    code: str,
    name: str,
    *,
    price: Any = 10.0,
    change_pct: Any = 0.5,
    amount: Any = 200_000_000.0,
    total_mv: Any = 20_000_000_000.0,
    pe_ttm: Any = 10.0,
    pb_ratio: Any = 1.0,
    volume_ratio: Any = 1.2,
    turnover_rate: Any = 2.0,
    industry: str = "银行",
    observed_at: Optional[pd.Timestamp] = _BASE_OBSERVED,
    market_flag: Optional[str] = None,
) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "code": code,
        "name": name,
        "price": price,
        "change_pct": change_pct,
        "amount": amount,
        "total_mv": total_mv,
        "circ_mv": total_mv * 0.6 if isinstance(total_mv, (int, float)) else total_mv,
        "pe_ttm": pe_ttm,
        "pb_ratio": pb_ratio,
        "volume_ratio": volume_ratio,
        "turnover_rate": turnover_rate,
        "industry": industry,
        "observed_at": observed_at,
    }
    if market_flag is not None:
        row["market_flag"] = market_flag
    return row


def _snapshot(rows: List[Dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _run(snapshot: pd.DataFrame, *, max_results: int = 20, **kwargs: Any) -> Dict[str, Any]:
    return builtin_engine.run_screen(
        snapshot,
        max_results=max_results,
        snapshot_source="eastmoney_clist",
        snapshot_fetched_at="2026-12-18T10:31:00+08:00",
        **kwargs,
    )


class SnapshotNormalizationTest(unittest.TestCase):
    """快照列归一化：东财 clist f 字段映射为标准列，TTM 口径名实一致。"""

    def test_normalizes_eastmoney_clist_raw_fields(self) -> None:
        raw = pd.DataFrame(
            [
                {
                    "f12": "000001",
                    "f13": 0,
                    "f14": "平安银行",
                    "f2": 12.0,
                    "f3": 1.2,
                    "f6": 500_000_000.0,
                    "f8": 0.9,
                    "f10": 1.1,
                    "f20": 230_000_000_000.0,
                    "f21": 220_000_000_000.0,
                    "f100": "银行",
                    "f115": 6.5,
                    "f124": 1766032200,  # 2026-12-18 10:30 +08:00
                }
            ]
        )
        df = builtin_engine.normalize_snapshot(raw, source="eastmoney_clist")
        self.assertEqual("000001", df.iloc[0]["code"])
        self.assertEqual("平安银行", df.iloc[0]["name"])
        self.assertAlmostEqual(6.5, float(df.iloc[0]["pe_ttm"]))
        self.assertEqual("eastmoney_clist_f115_pe_ttm", builtin_engine.PE_TTM_CALIBER)
        observed = df.iloc[0]["observed_at"]
        self.assertIsNotNone(observed)
        self.assertEqual("+08:00", str(observed)[-6:])

    def test_non_finite_values_coerce_to_nan(self) -> None:
        raw = pd.DataFrame(
            [
                {
                    "f12": "000002",
                    "f14": "万科A",
                    "f2": "-",
                    "f3": 0.0,
                    "f6": 0.0,
                    "f20": "-",
                    "f115": "-",
                    "f23": "-",
                }
            ]
        )
        df = builtin_engine.normalize_snapshot(raw, source="eastmoney_clist")
        for column in ("price", "total_mv", "pe_ttm", "pb_ratio"):
            self.assertTrue(pd.isna(float(df.iloc[0][column])), column)

    def test_rejects_embedded_identifiers_before_normalization(self) -> None:
        raw = pd.DataFrame(
            [
                {"f12": "sh600000", "f14": "带前缀", "f2": 10.0},
                {"f12": "600000.SH", "f14": "带后缀", "f2": 10.0},
                {"f12": "ABC600000", "f14": "内嵌", "f2": 10.0},
                {"f12": "600000", "f14": "纯代码", "f2": 10.0},
            ]
        )
        df = builtin_engine.normalize_snapshot(raw, source="eastmoney_clist")
        codes = list(df["code"])
        self.assertEqual("", codes[0])
        self.assertEqual("", codes[1])
        self.assertEqual("", codes[2])
        self.assertEqual("600000", codes[3])

    def test_unsupported_source_rejected(self) -> None:
        with self.assertRaises(ValueError):
            builtin_engine.normalize_snapshot(pd.DataFrame(), source="akshare_em")


class SnapshotClockQualificationTest(unittest.TestCase):
    """供应商时钟资格：未知/未来时点不得当作合格输入或静默成功。"""

    def test_unknown_clock_rows_are_excluded_and_disclosed(self) -> None:
        rows = [
            _snapshot_row("600050", "时钟正常"),
            _snapshot_row("600051", "时钟缺失", observed_at=None),
        ]
        result = _run(_snapshot(rows))
        codes = [item["code"] for item in result["candidates"]]
        self.assertNotIn("600051", codes)
        self.assertEqual(
            1, result["qualification_counts"].get("clock_unknown_rows")
        )
        self.assertTrue(
            any("snapshot_clock_unknown_rows" in item for item in result["degradation"])
        )

    def test_future_clock_rows_are_excluded_and_disclosed(self) -> None:
        rows = [
            _snapshot_row("600050", "时钟正常"),
            _snapshot_row(
                "600052",
                "未来时钟",
                observed_at=_BASE_OBSERVED + pd.Timedelta(hours=3),
            ),
        ]
        result = _run(_snapshot(rows), now=_BASE_OBSERVED)
        codes = [item["code"] for item in result["candidates"]]
        self.assertNotIn("600052", codes)
        self.assertEqual(
            1, result["qualification_counts"].get("clock_future_rows")
        )

    def test_observations_strictly_after_assessment_clock_rejected(self) -> None:
        """无容差：严格晚于评估时钟即不合格，旧容差窗内（+200s）同样拒绝。"""
        rows = [
            _snapshot_row("600050", "时钟正常"),
            _snapshot_row(
                "600053",
                "旧容差窗内",
                observed_at=_BASE_OBSERVED + pd.Timedelta(seconds=200),
            ),
            _snapshot_row(
                "600054",
                "超时一秒",
                observed_at=_BASE_OBSERVED + pd.Timedelta(seconds=1),
            ),
        ]
        result = _run(_snapshot(rows), now=_BASE_OBSERVED)
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600050"], codes)
        self.assertEqual(
            2, result["qualification_counts"].get("clock_future_rows")
        )

    def test_observation_at_exact_assessment_clock_boundary_qualifies(self) -> None:
        """边界：观测等于评估时钟时刻仍合格（仅严格晚于者拒绝）。"""
        rows = [_snapshot_row("600050", "边界等时", observed_at=_BASE_OBSERVED)]
        result = _run(_snapshot(rows), now=_BASE_OBSERVED)
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600050"], codes)

    def test_all_unknown_clock_refuses_instead_of_empty_success(self) -> None:
        rows = [_snapshot_row("600050", "时钟缺失", observed_at=None)]
        with self.assertRaises(builtin_engine.SnapshotClockUnqualifiedError):
            _run(_snapshot(rows))

    def test_observed_and_fetched_clocks_are_reported_separately(self) -> None:
        result = _run(_snapshot([_snapshot_row("600050", "正常股份")]), now=_BASE_OBSERVED)
        self.assertEqual(
            "2026-12-18T10:30:00+08:00", result["snapshot_observed_at"]
        )
        self.assertEqual(
            "2026-12-18T10:31:00+08:00", result["snapshot_fetched_at"]
        )
        self.assertTrue(result["session_date"])

    def test_phase_and_session_derive_from_vendor_clock_with_real_calendar(self) -> None:
        """相位与交易日从供应商观测时钟判定（真实交易所日历，非抓取墙钟）。"""
        result = _run(_snapshot([_snapshot_row("600050", "正常股份")]), now=_BASE_OBSERVED)
        self.assertEqual("intraday", result["snapshot_phase"])
        self.assertEqual("2026-12-18", result["session_date"])

    def test_weekend_observation_never_masquerades_as_prior_session(self) -> None:
        """周六抓取时钟 + 周六观测：非交易日观测不得冒充上一会话数据。"""
        saturday_clock = pd.Timestamp("2026-12-19 10:31:00 +08:00")  # 周六
        rows = [
            _snapshot_row("600050", "周六观测", observed_at=saturday_clock - pd.Timedelta(minutes=1))
        ]
        with self.assertRaises(builtin_engine.SnapshotClockUnqualifiedError) as ctx:
            builtin_engine.run_screen(
                _snapshot(rows),
                max_results=20,
                snapshot_source="eastmoney_clist",
                snapshot_fetched_at="2026-12-19T10:31:00+08:00",
                now=saturday_clock,
            )
        self.assertIn("snapshot_stale_unavailable", str(ctx.exception))

    def test_weekend_capture_consumes_last_completed_session_rows(self) -> None:
        """周六抓取时钟归属上一已完成会话（周五）；周五观测仍合格并按会话日披露。"""
        saturday_clock = pd.Timestamp("2026-12-19 10:31:00 +08:00")  # 周六
        friday_observed = pd.Timestamp("2026-12-18 10:30:00 +08:00")  # 周五盘中
        rows = [_snapshot_row("600050", "周五观测", observed_at=friday_observed)]
        result = builtin_engine.run_screen(
            _snapshot(rows),
            max_results=20,
            snapshot_source="eastmoney_clist",
            snapshot_fetched_at="2026-12-19T10:31:00+08:00",
            now=saturday_clock,
        )
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600050"], codes)
        self.assertEqual("2026-12-18", result["session_date"])

    def test_premarket_capture_cannot_qualify_same_morning_rows(self) -> None:
        """盘前抓取时钟归属上一已完成会话；当日盘前观测不得冒充前一日数据。"""
        premarket_clock = pd.Timestamp("2026-12-18 09:01:00 +08:00")
        rows = [
            _snapshot_row(
                "600050",
                "昨收后观测",
                observed_at=pd.Timestamp("2026-12-17 15:00:00 +08:00"),
            ),
            _snapshot_row(
                "600051",
                "当日盘前观测",
                observed_at=pd.Timestamp("2026-12-18 09:00:00 +08:00"),
            ),
        ]
        result = builtin_engine.run_screen(
            _snapshot(rows),
            max_results=20,
            snapshot_source="eastmoney_clist",
            snapshot_fetched_at="2026-12-18T09:01:00+08:00",
            now=premarket_clock,
        )
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600050"], codes)
        self.assertEqual(1, result["qualification_counts"].get("stale_session_rows"))
        self.assertEqual("2026-12-17", result["session_date"])

    def test_post_close_publication_within_session_date_qualifies(self) -> None:
        """交易所日盘后发布（晚于收盘）仍属于当日会话，不得被窗口误剔除。"""
        post_close_clock = pd.Timestamp("2026-12-18 18:00:00 +08:00")
        rows = [
            _snapshot_row(
                "600050",
                "盘后发布观测",
                observed_at=pd.Timestamp("2026-12-18 15:30:00 +08:00"),
            )
        ]
        result = builtin_engine.run_screen(
            _snapshot(rows),
            max_results=20,
            snapshot_source="eastmoney_clist",
            snapshot_fetched_at="2026-12-18T18:00:00+08:00",
            now=post_close_clock,
        )
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600050"], codes)
        self.assertEqual("2026-12-18", result["session_date"])

    def test_result_records_assessment_clock(self) -> None:
        """未显式传 now 时，评估时钟取 snapshot_fetched_at 并记录于结果。"""
        result = _run(_snapshot([_snapshot_row("600050", "正常股份")]))
        self.assertEqual("2026-12-18T10:31:00+08:00", result["snapshot_as_of"])
        self.assertEqual("2026-12-18T10:30:00+08:00", result["snapshot_observed_at"])


class HardFilterTest(unittest.TestCase):
    """双低硬过滤 pinned 语义：闭区间、缺失不通过、ST/退名称排除。"""

    def test_pe_pb_bounds_are_inclusive(self) -> None:
        rows = [
            _snapshot_row("600001", "下界外", pe_ttm=-0.5),
            _snapshot_row("600002", "PE 零含", pe_ttm=0.0),
            _snapshot_row("600003", "PE 上界含", pe_ttm=15.0),
            _snapshot_row("600004", "PE 超界", pe_ttm=15.01),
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
            _snapshot_row("600010", "PE 缺失", pe_ttm=None),
            _snapshot_row("600011", "PB 缺失", pb_ratio=float("nan")),
            _snapshot_row("600012", "价格缺失", price=None),
            _snapshot_row("600013", "成交额缺失", amount=None),
            _snapshot_row("600014", "市值缺失", total_mv=None),
            _snapshot_row("600015", "完整行"),
        ]
        result = _run(_snapshot(rows))
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600015"], codes)
        waterfall = {step["filter"]: step for step in result["filter_waterfall"]}
        self.assertEqual(1, waterfall["pe_ttm_min"]["removed"])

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

    def test_missing_or_blank_name_fails_eligibility(self) -> None:
        """ST/退市是必需资格检查：名称缺失/空白按缺失处理不得入选。"""
        rows = [
            _snapshot_row("600040", "正常股份"),
            _snapshot_row("600041", None),
            _snapshot_row("600042", "   "),
        ]
        result = _run(_snapshot(rows))
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600040"], codes)
        st_step = next(
            step for step in result["filter_waterfall"] if step["filter"] == "exclude_st"
        )
        self.assertEqual(2, st_step["removed"])
        self.assertEqual(2, st_step["removed_missing"])

    def test_all_blank_names_disclosed_as_insufficient_data(self) -> None:
        """全部名称缺失：insufficient_data 披露，不伪装成"数据齐备但越界"。"""
        rows = [
            _snapshot_row("600043", None),
            _snapshot_row("600044", ""),
        ]
        result = _run(_snapshot(rows))
        self.assertEqual([], result["candidates"])
        degradation = " ".join(result["degradation"])
        self.assertIn("insufficient_data", degradation)
        self.assertNotIn("hard_filter_empty", degradation)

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


class AdmissionAndDedupTest(unittest.TestCase):
    """A 股准入、市场标志一致性与规范代码去重。"""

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
        admission = next(
            step for step in result["funnel"] if step["stage"] == "a_share_admission"
        )
        self.assertEqual(8, admission["count_in"])
        self.assertEqual(1, admission["count_out"])

    def test_beijing_ordinary_equities_are_admitted(self) -> None:
        rows = [
            _snapshot_row("430047", "北交普通股"),
            _snapshot_row("920002", "北交新代码"),
            _snapshot_row("833171", "北交普通股"),
            _snapshot_row("872931", "北交普通股"),
        ]
        result = _run(_snapshot(rows))
        self.assertEqual(4, len(result["candidates"]))

    def test_market_flag_mismatch_is_rejected(self) -> None:
        rows = [
            _snapshot_row("600050", "沪码沪标", market_flag="1"),
            _snapshot_row("600051", "沪码深标", market_flag="0"),
            _snapshot_row("000001", "深码深标", market_flag="0"),
        ]
        result = _run(_snapshot(rows))
        codes = [item["code"] for item in result["candidates"]]
        self.assertNotIn("600051", codes)
        self.assertIn("600050", codes)
        self.assertIn("000001", codes)
        self.assertEqual(
            1, result["qualification_counts"].get("market_mismatch_rows")
        )

    def test_identical_duplicates_merge_and_conflicts_excluded(self) -> None:
        duplicate = _snapshot_row("600060", "重复一致")
        conflicting_a = _snapshot_row("600061", "矛盾甲", pe_ttm=9.0)
        conflicting_b = _snapshot_row("600061", "矛盾乙", pe_ttm=12.0)
        rows = [
            _snapshot_row("600059", "正常股份"),
            duplicate,
            dict(duplicate),
            conflicting_a,
            conflicting_b,
        ]
        result = _run(_snapshot(rows))
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(codes.count("600060"), 1)
        self.assertNotIn("600061", codes)
        counts = result["qualification_counts"]
        self.assertEqual(1, counts.get("duplicates_removed_rows"))
        self.assertEqual(2, counts.get("duplicate_conflict_rows"))
        dedup = next(step for step in result["funnel"] if step["stage"] == "dedup")
        self.assertEqual(2, dedup["count_out"])


class DeterministicScoringTest(unittest.TestCase):
    """确定性复算与稳定平局：同快照逐字段一致；同分按代码升序；封顶保持前缀。"""

    def _rows(self) -> List[Dict[str, Any]]:
        rows = []
        for index in range(12):
            rows.append(
                _snapshot_row(
                    f"6001{index:02d}",
                    f"候选{index}",
                    pe_ttm=8.0 + (index % 4),
                    pb_ratio=0.8 + (index % 3) * 0.1,
                    amount=100_000_000.0 + index * 10_000_000.0,
                    total_mv=8_000_000_000.0 + index * 1_000_000_000.0,
                    price=5.0 + index,
                    change_pct=-1.0 + (index % 5) * 0.5,
                    industry=f"行业{index % 5}",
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
            [item["factor_scores"] for item in first["candidates"]],
            [item["factor_scores"] for item in second["candidates"]],
        )

    def test_row_order_reversal_does_not_change_output(self) -> None:
        rows = self._rows()
        forward = _run(_snapshot(rows))
        backward = _run(_snapshot(list(reversed(rows))))
        self.assertEqual(
            [item["code"] for item in forward["candidates"]],
            [item["code"] for item in backward["candidates"]],
        )
        self.assertEqual(
            [item["final_score"] for item in forward["candidates"]],
            [item["final_score"] for item in backward["candidates"]],
        )

    def test_identical_rows_rank_by_code_ascending(self) -> None:
        rows = [
            _snapshot_row("600082", "甲", pe_ttm=10.0, pb_ratio=1.0, industry="机械"),
            _snapshot_row("600081", "乙", pe_ttm=10.0, pb_ratio=1.0, industry="电力"),
            _snapshot_row("600083", "丙", pe_ttm=10.0, pb_ratio=1.0, industry="食品"),
        ]
        result = _run(_snapshot(rows))
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600081", "600082", "600083"], codes)
        scores = [item["final_score"] for item in result["candidates"]]
        self.assertEqual(scores[0], scores[1])
        self.assertEqual(scores[1], scores[2])

    def test_capped_run_preserves_prefix_of_full_ordering(self) -> None:
        snapshot = _snapshot(self._rows())
        capped = _run(snapshot, max_results=3)
        full = _run(snapshot, max_results=10)
        capped_codes = [item["code"] for item in capped["candidates"]]
        full_prefix = [item["code"] for item in full["candidates"]][:3]
        self.assertEqual(full_prefix, capped_codes)
        full_scores = [item["final_score"] for item in full["candidates"]][:3]
        capped_scores = [item["final_score"] for item in capped["candidates"]]
        self.assertEqual(full_scores, capped_scores)

    def test_scores_within_unit_range_and_max_results_respected(self) -> None:
        snapshot = _snapshot(self._rows())
        result = _run(snapshot, max_results=5)
        self.assertEqual(5, len(result["candidates"]))
        self.assertEqual(5, result["returned_count"])
        for item in result["candidates"]:
            for value in item["factor_scores"].values():
                self.assertTrue(0.0 <= value <= 100.0)
            self.assertTrue(0.0 <= item["screen_score"] <= 100.0)
        ranks = [item["rank"] for item in result["candidates"]]
        self.assertEqual(list(range(1, 6)), ranks)


class RiskAndPortfolioTest(unittest.TestCase):
    """风控软扣分与组合集中度约束（应用于返回 N 之前的完整队列）。"""

    def test_risk_flags_for_hot_candidates(self) -> None:
        rows = [
            _snapshot_row("600090", "高换手高量比", volume_ratio=5.0, turnover_rate=10.0),
            _snapshot_row("600091", "温和行"),
        ]
        result = _run(_snapshot(rows))
        by_code = {item["code"]: item for item in result["candidates"]}
        self.assertIn("abnormal_volume_ratio", by_code["600090"]["risk_flags"])
        self.assertIn("high_turnover", by_code["600090"]["risk_flags"])
        self.assertGreater(by_code["600090"]["risk_penalty"], 0.0)
        self.assertEqual([], by_code["600091"]["risk_flags"])

    def test_invalid_zero_pe_gets_risk_flag(self) -> None:
        rows = [_snapshot_row("600092", "零PE", pe_ttm=0.0)]
        result = _run(_snapshot(rows))
        flags = result["candidates"][0]["risk_flags"]
        self.assertIn("negative_or_invalid_pe", flags)

    def test_survivor_promotion_after_risk_penalty(self) -> None:
        """池内高分者被风险扣分后，队列后位幸存者晋升进返回 N。

        三只估值与因子同分，仅成交额产生的流动性优势约 4.7 分；过热行
        叠加放量与高换手共 6 分风险罚，扣分后跌出前 2，后位幸存者晋升。
        """
        rows = [
            _snapshot_row(
                "600095", "过热行", pe_ttm=10.0, pb_ratio=1.0,
                amount=300_000_000.0, volume_ratio=5.0, turnover_rate=9.0,
                industry="机械A",
            ),
            _snapshot_row("600096", "温和第二", pe_ttm=10.0, pb_ratio=1.0, amount=250_000_000.0, industry="机械B"),
            _snapshot_row("600097", "温和第三", pe_ttm=10.0, pb_ratio=1.0, amount=200_000_000.0, industry="机械C"),
        ]
        result = _run(_snapshot(rows), max_results=2)
        codes = [item["code"] for item in result["candidates"]]
        self.assertNotIn("600095", codes)
        self.assertEqual(["600096", "600097"], codes)

    def test_portfolio_concentration_penalizes_third_same_bucket(self) -> None:
        rows = [
            _snapshot_row("600100", "券商甲", industry="券商", pe_ttm=9.0),
            _snapshot_row("600101", "券商乙", industry="券商", pe_ttm=8.0),
            _snapshot_row("600102", "券商丙", industry="券商", pe_ttm=7.0),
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

    def test_factor_coverage_and_missing_factors_disclosed(self) -> None:
        rows = [
            _snapshot_row("600110", "软缺失量比", volume_ratio=None),
            _snapshot_row("600111", "完整行"),
        ]
        result = _run(_snapshot(rows))
        coverage = result["factor_data_coverage"]
        self.assertEqual(1, coverage.get("activity"))
        self.assertEqual(2, coverage.get("value"))
        by_code = {item["code"]: item for item in result["candidates"]}
        self.assertIn("activity", by_code["600110"]["missing_factors"])
        self.assertEqual([], by_code["600111"]["missing_factors"])

    def test_engine_refuses_when_cn_market_disabled(self) -> None:
        rows = [_snapshot_row("600050", "正常股份")]
        with patch("src.core.market_policy.get_config") as mock_config:
            mock_config.return_value.enabled_markets = ("hk", "us")
            with self.assertRaises(builtin_engine.MarketDisabledError):
                _run(_snapshot(rows))


class RawPrecisionAndFlagTest(unittest.TestCase):
    """硬过滤边界的原始精度与显式市场标志归一化。"""

    def test_pe_threshold_keeps_raw_decimal_precision(self) -> None:
        """f115 原始文本 15.000…001 在 float64 会舍入为 15，raw 判定应拒收。"""
        raw = pd.DataFrame(
            [
                {"f12": "600001", "f13": 1, "f14": "超精度PE", "f2": 10.0, "f3": 0.5,
                 "f6": 200_000_000.0, "f20": 20_000_000_000.0, "f23": 1.0,
                 "f115": "15.000000000000000001", "f124": 1797561000},
                {"f12": "600002", "f13": 1, "f14": "精确上界", "f2": 10.0, "f3": 0.5,
                 "f6": 200_000_000.0, "f20": 20_000_000_000.0, "f23": 1.0,
                 "f115": 15.0, "f124": 1797561000},
            ]
        )
        df = builtin_engine.normalize_snapshot(raw, source="eastmoney_clist")
        result = _run(df, now=_BASE_OBSERVED)
        codes = [item["code"] for item in result["candidates"]]
        self.assertNotIn("600001", codes)
        self.assertIn("600002", codes)
        pe_step = next(
            step for step in result["filter_waterfall"] if step["filter"] == "pe_ttm_max"
        )
        self.assertEqual(1, pe_step["removed_out_of_range"])

    def test_float_zero_market_flag_still_checked(self) -> None:
        """跨行 dtype 把显式 f13=0 变 0.0 时仍按数值归一化校验市场一致性。"""
        rows = [
            _snapshot_row("600001", "沪码深标float", market_flag=0.0),
            _snapshot_row("000002", "深码深标float", market_flag=0.0),
        ]
        result = _run(_snapshot(rows))
        codes = [item["code"] for item in result["candidates"]]
        self.assertNotIn("600001", codes)
        self.assertIn("000002", codes)

    def test_mixed_market_flag_forms_classified_exact(self) -> None:
        """混合 JSON 形态的 f13 行：真缺失跳过、数值等价归一、显式畸形计数。

        缺失（键缺省/null/"nan"）不猜；0/0.0/1/1.0/Decimal 等价；域矛盾、
        域外数值（2、"2"、"0.5"）与布尔（false）判不合格并计入
        market_mismatch_rows。
        """
        from decimal import Decimal

        def raw_row(code: str, name: str, **overrides: Any) -> Dict[str, Any]:
            row: Dict[str, Any] = {
                "f12": code,
                "f14": name,
                "f2": 10.0,
                "f3": 0.5,
                "f6": 200_000_000.0,
                "f8": 2.0,
                "f10": 1.2,
                "f20": 20_000_000_000.0,
                "f21": 18_000_000_000.0,
                "f23": 1.0,
                "f100": "银行",
                "f115": 6.0,
                "f124": 1797561000,
            }
            row.update(overrides)
            return row

        raw = pd.DataFrame(
            [
                raw_row("600101", "键缺省缺失"),  # f13 缺键 → pandas 缺失
                raw_row("600102", "null缺失", f13=None),
                raw_row("600103", "float等价", f13=1.0),
                raw_row("600104", "Decimal等价", f13=Decimal("1")),
                raw_row("600105", "沪码深标", f13=0),
                raw_row("600106", "域外整数", f13=2),
                raw_row("600107", "域外文本", f13="2"),
                raw_row("600108", "布尔标志", f13=False),
                raw_row("600109", "域外小数", f13="0.5"),
                raw_row("600110", "nan文本哨兵", f13="nan"),
            ]
        )
        df = builtin_engine.normalize_snapshot(raw, source="eastmoney_clist")
        result = _run(df, now=_BASE_OBSERVED)
        codes = {item["code"] for item in result["candidates"]}
        self.assertEqual({"600101", "600102", "600103", "600104", "600110"}, codes)
        counts = result["qualification_counts"]
        self.assertEqual(5, counts.get("market_mismatch_rows"))


class EmptyResultConvergenceTest(unittest.TestCase):
    """空结果与非空结果共用同一 payload 结构：漏斗恒含 returned 阶段；
    空因按准入/标志全剔、矛盾重复清空、必需字段缺失、真实越界区分披露。"""

    def _assert_converged_payload(self, result: Dict[str, Any]) -> None:
        self.assertEqual([], result["candidates"])
        self.assertEqual(0, result["returned_count"])
        self.assertEqual(0, result["candidate_count"])
        self.assertEqual({}, result["factor_data_coverage"])
        self.assertEqual([], result["portfolio_concentration_notes"])
        returned = result["funnel"][-1]
        self.assertEqual("returned", returned["stage"])
        self.assertEqual(0, returned["count_in"])
        self.assertEqual(0, returned["count_out"])

    def test_all_malformed_flags_disclose_admission_empty(self) -> None:
        rows = [
            _snapshot_row("600001", "畸形甲", market_flag=2),
            _snapshot_row("600002", "畸形乙", market_flag="2"),
            _snapshot_row("600003", "畸形丙", market_flag=False),
        ]
        result = _run(_snapshot(rows))
        self._assert_converged_payload(result)
        degradation = " ".join(result["degradation"])
        self.assertIn("a_share_admission_empty", degradation)
        self.assertNotIn("hard_filter_empty", degradation)
        self.assertNotIn("insufficient_data", degradation)
        self.assertEqual(3, result["qualification_counts"].get("market_mismatch_rows"))

    def test_all_out_of_threshold_discloses_hard_filter_empty(self) -> None:
        rows = [
            _snapshot_row("600001", "价格越界甲", price=100.0),
            _snapshot_row("600002", "价格越界乙", price=90.0),
        ]
        result = _run(_snapshot(rows))
        self._assert_converged_payload(result)
        degradation = " ".join(result["degradation"])
        self.assertIn("hard_filter_empty", degradation)
        self.assertNotIn("insufficient_data", degradation)
        self.assertNotIn("a_share_admission_empty", degradation)

    def test_all_non_equity_codes_disclose_admission_empty(self) -> None:
        rows = [
            _snapshot_row("110001", "可转债"),
            _snapshot_row("510300", "ETF"),
        ]
        result = _run(_snapshot(rows))
        self._assert_converged_payload(result)
        self.assertIn("a_share_admission_empty", " ".join(result["degradation"]))
        self.assertEqual(
            2, result["qualification_counts"].get("admission_rejected_rows")
        )

    def test_all_conflict_duplicates_disclose_dedup_conflict_empty(self) -> None:
        rows = [
            _snapshot_row("600061", "矛盾甲", pe_ttm=9.0),
            _snapshot_row("600061", "矛盾乙", pe_ttm=12.0),
        ]
        result = _run(_snapshot(rows))
        self._assert_converged_payload(result)
        degradation = " ".join(result["degradation"])
        self.assertIn("dedup_conflict_empty", degradation)
        self.assertNotIn("a_share_admission_empty", degradation)


class SessionWindowTest(unittest.TestCase):
    """会话窗口资格：过期会话行剔除、全过期拒绝、盘前窗口回退。"""

    def test_older_session_rows_excluded_with_disclosure(self) -> None:
        """盘中运行时混入的上一会话观测被剔除并披露，不参与排名。"""
        rows = [
            _snapshot_row("600050", "当日观测"),
            _snapshot_row(
                "600051",
                "上一会话观测",
                observed_at=_BASE_OBSERVED - pd.Timedelta(days=1),
            ),
        ]
        result = _run(_snapshot(rows), now=_BASE_OBSERVED)
        codes = [item["code"] for item in result["candidates"]]
        self.assertNotIn("600051", codes)
        self.assertIn("600050", codes)
        self.assertEqual(
            1, result["qualification_counts"].get("stale_session_rows")
        )
        self.assertTrue(
            any("snapshot_stale_session_rows" in item for item in result["degradation"])
        )

    def test_all_stale_sessions_refuse_as_unavailable(self) -> None:
        rows = [
            _snapshot_row(
                "600051",
                "上一会话观测",
                observed_at=_BASE_OBSERVED - pd.Timedelta(days=1),
            )
        ]
        with self.assertRaises(builtin_engine.SnapshotClockUnqualifiedError) as ctx:
            _run(_snapshot(rows), now=_BASE_OBSERVED)
        self.assertIn("snapshot_stale_unavailable", str(ctx.exception))

    def test_premarket_fetch_uses_previous_completed_session(self) -> None:
        """盘前抓取：上一已完成会话内的观测仍合格（合法使用最后完成会话）。"""
        premarket_now = _BASE_OBSERVED - pd.Timedelta(hours=2)  # 08:30 盘前
        rows = [
            # 上一交易日（12-17）的盘中观测
            _snapshot_row(
                "600050",
                "昨收观测",
                observed_at=_BASE_OBSERVED - pd.Timedelta(days=1),
            )
        ]
        result = _run(_snapshot(rows), now=premarket_now)
        codes = [item["code"] for item in result["candidates"]]
        self.assertEqual(["600050"], codes)


class PrecisionAndCanonicalSnapshotTest(unittest.TestCase):
    """精确十进制文本同时驱动硬过滤与去重签名；规范快照定义贯穿存取。"""

    def _precision_duplicate_rows(self, reverse: bool) -> pd.DataFrame:
        def raw_row(pe_text: str) -> Dict[str, Any]:
            return {
                "f12": "600060", "f13": 1, "f14": "重复行", "f2": 10.0, "f3": 0.5,
                "f6": 200_000_000.0, "f20": 20_000_000_000.0, "f23": 1.0,
                "f100": "银行", "f115": pe_text, "f124": 1797561000,
            }

        rows = [raw_row("15.000000000000000001"), raw_row("15")]
        if reverse:
            rows.reverse()
        return builtin_engine.normalize_snapshot(pd.DataFrame(rows), source="eastmoney_clist")

    def test_decimal_precision_duplicates_conflict_regardless_of_order(self) -> None:
        """仅精确文本不同的同码重复行整组排除，行序反转结果不变。"""
        for reverse in (False, True):
            result = _run(self._precision_duplicate_rows(reverse))
            self.assertEqual([], result["candidates"])
            self.assertEqual(
                2, result["qualification_counts"].get("duplicate_conflict_rows")
            )

    def test_snapshot_store_columns_cover_all_eligibility_fields(self) -> None:
        """规范快照定义包含精确文本伴随列、市场标志、软因子与观测时钟。"""
        columns = builtin_engine.SNAPSHOT_STORE_COLUMNS
        for column in (
            "code",
            "name",
            "market_flag",
            "industry",
            "observed_at",
            "volume_ratio",
            "turnover_rate",
            "price__text",
            "change_pct__text",
            "amount__text",
            "total_mv__text",
            "pe_ttm__text",
            "pb_ratio__text",
        ):
            self.assertIn(column, columns)

    def test_restore_snapshot_frame_round_trips_precision_and_timezone(self) -> None:
        """存取往返：精确文本保留为文本，observed_at 还原为上海时区。"""
        raw = pd.DataFrame(
            [
                {"f12": "600001", "f13": 1, "f14": "超精度PE", "f2": 10.0, "f3": 0.5,
                 "f6": 200_000_000.0, "f20": 20_000_000_000.0, "f23": 1.0,
                 "f115": "15.000000000000000001", "f124": 1797561000},
            ]
        )
        normalized = builtin_engine.normalize_snapshot(raw, source="eastmoney_clist")
        columns = [
            column for column in builtin_engine.SNAPSHOT_STORE_COLUMNS
            if column in normalized.columns
        ]
        frame = normalized[columns]
        payload = {
            "columns": columns,
            "rows": [
                [builtin_engine._json_safe(row.get(column)) for column in columns]
                for _, row in frame.iterrows()
            ],
            "source": "eastmoney_clist",
        }
        restored = builtin_engine.restore_snapshot_frame(payload)
        self.assertEqual(
            "15.000000000000000001", restored.iloc[0]["pe_ttm__text"]
        )
        observed = restored.iloc[0]["observed_at"]
        self.assertEqual("Asia/Shanghai", str(observed.tz))
        self.assertEqual("2026-12-18T10:30:00+08:00", observed.isoformat())

    def test_restore_snapshot_frame_handles_mixed_iso_precision(self) -> None:
        """整数秒与带小数秒的 ISO 混合不得因首行格式推断在复算时丢行。"""
        raw = pd.DataFrame(
            [
                {"f12": "600001", "f13": 1, "f14": "整秒观测", "f2": 10.0, "f3": 0.5,
                 "f6": 200_000_000.0, "f20": 20_000_000_000.0, "f23": 1.0,
                 "f115": 6.0, "f124": 1797561000},
                {"f12": "600002", "f13": 1, "f14": "小数秒观测", "f2": 10.0, "f3": 0.5,
                 "f6": 200_000_000.0, "f20": 20_000_000_000.0, "f23": 1.0,
                 "f115": 6.0, "f124": 1797561000.5},
            ]
        )
        normalized = builtin_engine.normalize_snapshot(raw, source="eastmoney_clist")
        original = _run(normalized, now=_BASE_OBSERVED)
        columns = [
            column for column in builtin_engine.SNAPSHOT_STORE_COLUMNS
            if column in normalized.columns
        ]
        frame = normalized[columns]
        payload = {
            "columns": columns,
            "rows": [
                [builtin_engine._json_safe(row.get(column)) for column in columns]
                for _, row in frame.iterrows()
            ],
            "source": "eastmoney_clist",
        }
        restored = builtin_engine.restore_snapshot_frame(payload)
        self.assertEqual(2, len(restored))
        self.assertEqual(0, int(restored["observed_at"].isna().sum()))
        replay = _run(restored, now=_BASE_OBSERVED)
        self.assertEqual(
            [(item["code"], item["rank"]) for item in original["candidates"]],
            [(item["code"], item["rank"]) for item in replay["candidates"]],
        )


class NonFiniteAndCoverageTest(unittest.TestCase):
    """非有限因子按缺失处理；覆盖按因子输入的联合可用行数计数。"""

    def test_infinite_volume_ratio_treated_as_missing(self) -> None:
        """+Inf 量比不进入评分、风控与覆盖，按缺失披露。"""
        rows = [
            _snapshot_row("600050", "Inf 量比", volume_ratio=float("inf")),
            _snapshot_row("600051", "正常行"),
        ]
        result = _run(_snapshot(rows))
        by_code = {item["code"]: item for item in result["candidates"]}
        self.assertIn("activity", by_code["600050"]["missing_factors"])
        self.assertNotIn("abnormal_volume_ratio", by_code["600050"]["risk_flags"])
        self.assertEqual(
            1,
            result["factor_data_coverage"].get("activity"),
            "联合可用行数只应计入完整行",
        )

    def test_joint_factor_coverage_counts_rows_usable_for_factor(self) -> None:
        """覆盖按行联合判定：pe 与 pb 缺失行错开时取交集而非各自计数取 min。"""
        rows = [
            _snapshot_row("600110", "pe 缺失甲", pe_ttm=None),
            _snapshot_row("600111", "pe 缺失乙", pe_ttm=None),
            _snapshot_row("600112", "pb 缺失甲", pb_ratio=None),
            _snapshot_row("600113", "pb 缺失乙", pb_ratio=None),
            _snapshot_row("600114", "完整行"),
        ]
        result = _run(_snapshot(rows))
        self.assertEqual(1, result["factor_data_coverage"].get("value"))

    def test_entirely_missing_input_column_zeroes_factor_coverage(self) -> None:
        """量比列整列缺失时，activity/stability 无任何完整观测（计 0），
        与候选级 missing_factors 一致。"""
        rows = [
            {
                "code": "600120",
                "name": "无量比列",
                "price": 10.0,
                "change_pct": 0.5,
                "amount": 200_000_000.0,
                "total_mv": 20_000_000_000.0,
                "pe_ttm": 6.0,
                "pb_ratio": 1.0,
                "turnover_rate": 2.0,
                "industry": "银行",
                "observed_at": _BASE_OBSERVED,
            }
        ]
        result = _run(_snapshot(rows))
        coverage = result["factor_data_coverage"]
        self.assertEqual(0, coverage.get("activity"))
        self.assertEqual(0, coverage.get("stability"))
        self.assertEqual(1, coverage.get("value"))
        for item in result["candidates"]:
            self.assertIn("activity", item["missing_factors"])
            self.assertIn("stability", item["missing_factors"])


if __name__ == "__main__":
    unittest.main()
