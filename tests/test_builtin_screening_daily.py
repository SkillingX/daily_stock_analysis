# -*- coding: utf-8 -*-
"""内置选股日线策略与 pinned 注册表回归（#182）。

- 日线特征逐式对齐旧 AlphaSift pinned ``compute_daily_features``（验收
  fixture 数值：breakout signal 95.5794 / pullback 75.7962 / 全涨窗口
  neutral RSI 的恰 60 分资格边界）。
- 日线硬过滤策略经注入回调完成有界富化与 fail-closed 资格。
- 日线 as-of（冻结时钟推导的已完成交易日）与快照会话日分离。
- 注册表 dual_low 与 #180 模块常量零漂移；shrink_pullback 保持旧有效
  规则（不含上游未升版的 volatility/drawdown/ATR 否决与覆盖）。
"""

from __future__ import annotations

import unittest
from typing import Any, Dict
from unittest.mock import patch

import numpy as np
import pandas as pd

from src.config import Config
from src.storage import DatabaseManager, ScreeningRun

from src.services.screening import builtin_engine as be
from src.services.screening.daily_features import compute_daily_features
from src.services.screening.legacy_strategies import (
    load_screening_strategies,
)


def _daily_frame(last_close: float, last_open: float, multiplier: float, *, pullback_shape: bool = False) -> pd.DataFrame:
    if pullback_shape:
        close = np.r_[np.linspace(12, 10, 50), np.linspace(10, 10.1, 21), last_close]
    else:
        close = np.r_[np.linspace(8, 10, 51), np.linspace(10, 10.4, 20), last_close]
    opened = np.r_[close[:-1] * 0.997, last_open]
    volume = np.r_[np.full(71, 1_000_000), 1_000_000 * multiplier]
    return pd.DataFrame(
        {
            "date": pd.bdate_range(end="2026-12-18", periods=72),
            "open": opened,
            "high": np.maximum(opened, close) * 1.01,
            "low": np.minimum(opened, close) * 0.99,
            "close": close,
            "volume": volume,
            "amount": 150_000_000,
            "pct_chg": pd.Series(close).pct_change().fillna(0).to_numpy() * 100,
        }
    )


class PinnedDailyFeaturesTestCase(unittest.TestCase):
    """pinned 日线特征数值与严格资格。"""

    def test_breakout_signal_matches_pinned_value(self) -> None:
        features = compute_daily_features(
            _daily_frame(10.75, 10.50, 1.5), as_of_date="2026-12-18"
        )
        assert features is not None
        self.assertEqual(features["signal_score"], 95.5794)
        self.assertEqual(features["breakout_20d_pct"], 2.342)
        self.assertEqual(features["body_pct"], 2.381)
        self.assertEqual(features["volume_ratio_20d"], 1.5)
        self.assertEqual(features["consolidation_days_20d"], 20)
        # 全涨窗口（loss 恒 0）→ RSI None → neutral，不归一化为 100。
        self.assertEqual(features["rsi_status"], "neutral")

    def test_pullback_signal_matches_pinned_value(self) -> None:
        features = compute_daily_features(
            _daily_frame(10.32, 10.37, 1.1), as_of_date="2026-12-18"
        )
        assert features is not None
        self.assertEqual(features["signal_score"], 75.7962)
        self.assertEqual(features["pullback_to_ma20_pct"], 1.018)
        self.assertEqual(features["volume_ratio_20d"], 1.1)

    def test_all_gain_rsi_keeps_qualification_boundary(self) -> None:
        """600009 边界：neutral RSI + MACD neutral → 恰 60 分（合格）。

        若把零损失归一化为 RSI=100 将扣 6 分导致资格翻转——pinned 语义
        明确要求零损失按 neutral 处理。
        """
        features = compute_daily_features(
            _daily_frame(10.45, 10.35, 1.5, pullback_shape=True),
            as_of_date="2026-12-18",
        )
        assert features is not None
        self.assertEqual(features["signal_score"], 60.0)
        self.assertEqual(features["breakout_20d_pct"], 2.4409)
        self.assertEqual(features["body_pct"], 0.9662)
        self.assertEqual(features["volume_ratio_20d"], 1.5)
        self.assertEqual(features["rsi_status"], "neutral")
        self.assertEqual(features["macd_status"], "neutral")

    def test_post_as_of_bar_never_affects_features(self) -> None:
        frame = _daily_frame(10.75, 10.50, 1.5)
        features = compute_daily_features(frame, as_of_date="2026-12-18")
        future = frame.copy()
        future.loc[len(future)] = {
            "date": pd.Timestamp("2026-12-21"),
            "open": 99.0,
            "high": 100.0,
            "low": 98.0,
            "close": 99.0,
            "volume": 9_000_000,
            "amount": 150_000_000,
            "pct_chg": -60.0,
        }
        features_with_future = compute_daily_features(future, as_of_date="2026-12-18")
        assert features is not None and features_with_future is not None
        self.assertEqual(
            features["signal_score"], features_with_future["signal_score"]
        )

    def test_incomplete_ohlcv_rows_dropped_and_disclosed(self) -> None:
        """缺失成交量行整行剔除（不补值），窗口仍收在 as-of 才可用。"""
        frame = _daily_frame(10.75, 10.50, 1.5).copy()
        frame.loc[70, "volume"] = np.nan
        features = compute_daily_features(frame, as_of_date="2026-12-18")
        assert features is not None
        self.assertEqual(features["daily_data_points"], 71)
        self.assertIn("strict_ohlcv_dropped_rows=1", features["daily_quality_flags"])

    def test_window_not_completed_to_as_of_is_unusable(self) -> None:
        frame = _daily_frame(10.75, 10.50, 1.5).iloc[:-1]
        self.assertIsNone(compute_daily_features(frame, as_of_date="2026-12-18"))

    def test_identical_duplicate_session_collapses_deterministically(self) -> None:
        """同会话日完全一致的重复观测折叠为一行：特征与单份窗口一致。"""
        base = _daily_frame(10.75, 10.50, 1.5)
        duplicated = pd.concat([base, base.tail(1)], ignore_index=True)
        features = compute_daily_features(duplicated, as_of_date="2026-12-18")
        reference = compute_daily_features(base, as_of_date="2026-12-18")
        assert features is not None and reference is not None
        self.assertEqual(features["daily_data_points"], reference["daily_data_points"])
        self.assertEqual(features["volume_ratio_20d"], reference["volume_ratio_20d"])
        self.assertEqual(features["signal_score"], reference["signal_score"])
        # 折叠事实如实披露（原始行数 − 合格行数）。
        self.assertIn(
            "strict_ohlcv_dropped_rows=1", features["daily_quality_flags"]
        )
        self.assertNotIn("strict_daily_conflict_dropped_rows", features["daily_quality_flags"])

    def test_conflicting_as_of_session_fail_closed_both_orderings(self) -> None:
        """as-of 会话日矛盾观测整组不合格：任一输入行序都 fail-closed。"""
        base = _daily_frame(10.75, 10.50, 1.5)
        conflicting = base.tail(1).assign(volume=1_000_000)
        low_last = pd.concat([base.iloc[:-1], conflicting, base.tail(1)], ignore_index=True)
        high_last = pd.concat([base, conflicting], ignore_index=True)
        self.assertIsNone(compute_daily_features(low_last, as_of_date="2026-12-18"))
        self.assertIsNone(compute_daily_features(high_last, as_of_date="2026-12-18"))

    def test_conflicting_mid_window_session_dropped_and_disclosed(self) -> None:
        """窗口中段会话日矛盾观测整组剔除并披露，窗口仍收在 as-of 可用。"""
        base = _daily_frame(10.75, 10.50, 1.5)
        conflict_index = base.index[len(base) - 10]
        conflicting = base.loc[[conflict_index]].assign(volume=42_000_000)
        mixed = pd.concat(
            [base.iloc[:-1], conflicting, base.tail(1)], ignore_index=True
        )
        features = compute_daily_features(mixed, as_of_date="2026-12-18")
        reference = compute_daily_features(base, as_of_date="2026-12-18")
        assert features is not None and reference is not None
        # 矛盾会话两行都剔除：点数 −2（原会话行不再计入）。
        self.assertEqual(
            features["daily_data_points"],
            reference["daily_data_points"] - 1,
        )
        self.assertIn(
            "strict_daily_conflict_dropped_rows=2", features["daily_quality_flags"]
        )
        self.assertEqual(features["volume_ratio_20d"], reference["volume_ratio_20d"])

    def test_impossible_candle_rows_rejected(self) -> None:
        """不可能 K 线（high 低于 open/close 或 low 高于 open/close）整行剔除。"""
        base = _daily_frame(10.75, 10.50, 1.5)
        # as-of 会话行畸形 → 窗口不再收在 as-of → fail-closed。
        invalid_final = base.copy()
        invalid_final.loc[invalid_final.index[-1], "high"] = 10.0
        self.assertIsNone(compute_daily_features(invalid_final, as_of_date="2026-12-18"))
        # 窗口中段畸形行剔除后窗口仍收在 as-of：可用并披露剔除数。
        invalid_mid = base.copy()
        invalid_mid.loc[invalid_mid.index[30], "low"] = 99.0
        features = compute_daily_features(invalid_mid, as_of_date="2026-12-18")
        reference = compute_daily_features(base, as_of_date="2026-12-18")
        assert features is not None and reference is not None
        self.assertEqual(
            features["daily_data_points"], reference["daily_data_points"] - 1
        )
        self.assertIn(
            "strict_ohlcv_dropped_rows=1", features["daily_quality_flags"]
        )
        self.assertNotIn("strict_daily_conflict_dropped_rows", features["daily_quality_flags"])

    def test_malformed_as_of_cutoff_fails_closed(self) -> None:
        """不可解析的截止日无有效窗口判定，fail-closed 返回 None。"""
        frame = _daily_frame(10.75, 10.50, 1.5)
        self.assertIsNone(compute_daily_features(frame, as_of_date="not-a-date"))


class StrictDailySessionScreenPathTestCase(unittest.TestCase):
    """provider/history→screen 全路径：同会话日冲突观测不因行序翻转资格。"""

    _AS_OF = "2026-12-18"
    _NOW = pd.Timestamp("2026-12-19T10:00:00+08:00")

    def _run_screen_with_history(self, raw: pd.DataFrame) -> Dict[str, Any]:
        from unittest.mock import patch

        from src.services.screening import builtin_engine
        from src.services.screening.service import BuiltinScreeningService

        as_of = self._AS_OF

        class Provider:
            def get_daily_data(self, stock_code: str, *, end_date: str, **kwargs: Any):
                assert stock_code == "600001" and end_date == as_of
                return raw, "SyntheticDailyProvider"

        service = BuiltinScreeningService(
            config=Config(screening_builtin_enabled=True)
        )
        snapshot = builtin_engine.normalize_snapshot(
            _snapshot_frame(daily_mode=True).head(1)
        )
        with patch(
            "src.services.history_loader._get_fetcher_manager",
            return_value=Provider(),
        ):
            return builtin_engine.run_screen(
                snapshot,
                max_results=20,
                snapshot_source="eastmoney_clist",
                enabled_markets=("cn",),
                strategy="volume_breakout",
                now=self._NOW,
                snapshot_fetched_at=self._NOW.isoformat(),
                daily_fetch_factory=service._daily_fetch_factory(),
            )

    def test_valid_and_identical_duplicate_qualify_identically(self) -> None:
        base = _daily_frame(10.75, 10.50, 1.5)
        identical = pd.concat([base, base.tail(1)], ignore_index=True)
        valid = self._run_screen_with_history(base)
        duplicated = self._run_screen_with_history(identical)
        for result in (valid, duplicated):
            self.assertEqual(result["daily_as_of"], self._AS_OF)
            self.assertEqual(
                [item["code"] for item in result["candidates"]], ["600001"]
            )

    def test_conflicting_and_impossible_sessions_never_qualify(self) -> None:
        base = _daily_frame(10.75, 10.50, 1.5)
        conflicting = base.tail(1).assign(volume=1_000_000)
        low_last = pd.concat([base.iloc[:-1], conflicting, base.tail(1)], ignore_index=True)
        high_last = pd.concat([base, conflicting], ignore_index=True)
        impossible = base.copy()
        impossible.loc[impossible.index[-1], "high"] = 10.0
        for raw in (low_last, high_last, impossible):
            result = self._run_screen_with_history(raw)
            self.assertEqual(result["daily_as_of"], self._AS_OF)
            self.assertEqual(result["candidates"], [])


class PinnedRegistryTestCase(unittest.TestCase):
    """pinned 注册表与 #180 常量零漂移。"""

    def test_dual_low_registry_matches_module_constants(self) -> None:
        definition = load_screening_strategies()["dual_low"]
        self.assertEqual(definition.version, be.STRATEGY_VERSION)
        self.assertEqual(dict(definition.hard_filters), dict(be.HARD_FILTERS))
        self.assertEqual(dict(definition.factor_weights), dict(be.FACTOR_WEIGHTS))
        # profile 比较取引擎实际消费的合并结果（YAML 中引擎不消费的键
        # ——如 low_llm_confidence——按上游语义忽略）。
        self.assertEqual(be._scoring_profile(definition), be._scoring_profile())
        self.assertEqual(be._risk_profile(definition), be._risk_profile())
        self.assertEqual(
            {k: list(v) for k, v in definition.portfolio_profile["buckets"].items()},
            {k: list(v) for k, v in be.PORTFOLIO_BUCKETS.items()},
        )
        self.assertEqual(
            int(definition.portfolio_profile["max_same_bucket"]),
            be.PORTFOLIO_MAX_SAME_BUCKET,
        )

    def test_shrink_pullback_keeps_previous_effective_rules(self) -> None:
        """上游未升版追加的否决与覆盖不进入 pinned 规则（旧安装版语义）。"""
        definition = load_screening_strategies()["shrink_pullback"]
        for veto in (
            "volatility_20d_pct_max",
            "max_drawdown_20d_pct_min",
            "atr_20_pct_max",
        ):
            self.assertNotIn(veto, definition.hard_filters)
        for override in (
            "stability_high_volatility_pct",
            "stability_max_drawdown_floor_pct",
            "stability_high_atr_pct",
        ):
            self.assertNotIn(override, definition.scoring_profile)
        self.assertEqual(definition.version, "1.1")

    def test_all_strategies_configure_factor_weights(self) -> None:
        """八策略全部配置 factor_weights，tech_weight 回退不必要。"""
        for strategy_id, definition in load_screening_strategies().items():
            weights = be.normalized_factor_weights(definition.factor_weights)
            self.assertAlmostEqual(sum(weights.values()), 1.0, places=6)
            self.assertTrue(definition.factor_weights)

    def test_theme_heat_weights_match_pinned_values(self) -> None:
        weights = {
            strategy_id: definition.factor_weights.get("theme_heat", 0.0)
            for strategy_id, definition in load_screening_strategies().items()
        }
        self.assertEqual(weights["balanced_alpha"], 0.05)
        self.assertEqual(weights["momentum_quality"], 0.06)
        self.assertEqual(weights["capital_heat"], 0.10)
        self.assertEqual(weights["volume_breakout"], 0.08)

    def test_daily_strategies_are_the_pinned_two(self) -> None:
        daily = [
            strategy_id
            for strategy_id, definition in load_screening_strategies().items()
            if be.requires_daily_features(definition.hard_filters)
        ]
        self.assertEqual(sorted(daily), ["shrink_pullback", "volume_breakout"])


_DUAL_LOW_SNAPSHOT_ROWS = (
    ("600001", "同分样本甲", {}),
    ("600002", "同分样本乙", {}),
    ("600003", "真实零值", {"f115": 0, "f23": 0, "f9": 0, "f3": -3.2}),
    ("600004", "缺硬因子", {"f115": None}),
    ("600005", "缺软因子", {"f10": None, "f8": None}),
    ("600006", "成交额差一元", {"f6": 49_999_999}),
    ("600007", "ST 样本", {}),
    ("600008", "样本退", {}),
    ("600009", "经营口径分歧", {"f115": 18}),
    ("600010", "成交额恰达标", {"f6": 50_000_000}),
    ("600011", "高换手风险", {"f3": 4.2, "f10": 4.4, "f8": 8.3, "f6": 310_000_000}),
)


def _snapshot_frame(*, daily_mode: bool, quote_time: Any = None) -> pd.DataFrame:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    quote_time = quote_time or datetime(
        2026, 12, 18, 15, 0, tzinfo=ZoneInfo("Asia/Shanghai")
    )
    rows = []
    for code, name, changes in _DUAL_LOW_SNAPSHOT_ROWS:
        row: Dict[str, Any] = {
            "f12": code,
            "f14": name,
            "f2": 10,
            "f3": 0.5,
            "f6": 150_000_000,
            "f20": 50_000_000_000,
            "f21": 21_000_000_000,
            "f115": 7,
            "f23": 0.8,
            "f10": 1.2,
            "f8": 2,
            "f100": "机械",
            "f124": int(quote_time.timestamp()),
        }
        if daily_mode:
            if code in ("600001", "600005", "600009"):
                row.update({"f2": 10.75, "f3": 3.5, "f8": 4, "f10": 2.8})
            if code in ("600002", "600010"):
                row.update({"f2": 10.32, "f3": -0.2, "f8": 2, "f10": 1.1})
        row.update(changes)
        rows.append(row)
    frame = pd.DataFrame(rows)
    frame["f13"] = frame["f12"].map(lambda code: 1 if code.startswith("6") else 0)
    return frame


def _daily_features_fixture(session_date: str, codes: list[str]) -> Dict[str, Dict[str, Any]]:
    params = {
        "600001": (10.75, 10.50, 1.5, False),
        "600005": (10.75, 10.50, 1.2, False),
        "600002": (10.32, 10.37, 1.1, False),
        "600010": (10.32, 10.37, 1.6, False),
        "600009": (10.45, 10.35, 1.5, True),
    }
    out: Dict[str, Dict[str, Any]] = {}
    for code in codes:
        if code not in params:
            continue
        last_close, last_open, multiplier, pullback_shape = params[code]
        features = compute_daily_features(
            _daily_frame(
                last_close, last_open, multiplier, pullback_shape=pullback_shape
            ),
            as_of_date=session_date,
        )
        if features:
            features["daily_source"] = "AcceptanceDaily"
            out[code] = features
    return out


class DailyStrategyEngineTestCase(unittest.TestCase):
    """日线硬过滤策略经注入回调完成资格与排名。"""

    _NOW = pd.Timestamp("2026-12-19T10:00:00+08:00")

    def _run(self, strategy: str, frame: pd.DataFrame, **kwargs: Any) -> Dict[str, Any]:
        run_kwargs: Dict[str, Any] = {
            "now": self._NOW,
            "snapshot_fetched_at": "2026-12-19T10:00:00+08:00",
        }
        run_kwargs.update(kwargs)
        return be.run_screen(
            frame,
            max_results=20,
            snapshot_source="eastmoney_clist",
            enabled_markets=("cn",),
            strategy=strategy,
            **run_kwargs,
        )

    def test_volume_breakout_accepts_and_rejects_by_final_day_volume(self) -> None:
        normalized = be.normalize_snapshot(_snapshot_frame(daily_mode=True))
        result = self._run(
            "volume_breakout",
            normalized,
            daily_fetch_factory=lambda as_of: (
                lambda codes: _daily_features_fixture(as_of, codes)
            ),
        )
        codes = [item["code"] for item in result["candidates"]]
        self.assertIn("600001", codes)
        self.assertNotIn("600005", codes)
        # 600009：neutral RSI 恰 60 分资格边界（pinned 零损失语义）。
        self.assertIn("600009", codes)
        self.assertTrue(result["daily_enriched"])
        self.assertEqual(result["daily_as_of"], "2026-12-18")

    def test_shrink_pullback_accepts_and_rejects_by_final_day_volume(self) -> None:
        normalized = be.normalize_snapshot(_snapshot_frame(daily_mode=True))
        result = self._run(
            "shrink_pullback",
            normalized,
            daily_fetch_factory=lambda as_of: (
                lambda codes: _daily_features_fixture(as_of, codes)
            ),
        )
        codes = [item["code"] for item in result["candidates"]]
        self.assertIn("600002", codes)
        self.assertNotIn("600010", codes)

    def test_daily_as_of_separates_intraday_quote_session(self) -> None:
        """周五 10:30 盘中：快照会话是周五，日线 as-of 是周四。"""
        from datetime import datetime
        from zoneinfo import ZoneInfo

        intraday = datetime(2026, 12, 18, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
        normalized = be.normalize_snapshot(
            _snapshot_frame(daily_mode=True, quote_time=intraday)
        )
        requested: list[str] = []
        end_dates: list[str] = []

        def factory(as_of: str) -> Any:
            def fetch(codes: list[str]) -> Dict[str, Dict[str, Any]]:
                requested.extend(codes)
                end_dates.append(as_of)
                return _daily_features_fixture(as_of, codes)

            return fetch

        result = self._run(
            "volume_breakout",
            normalized,
            now=pd.Timestamp(intraday),
            snapshot_fetched_at="2026-12-18T10:30:00+08:00",
            daily_fetch_factory=factory,
        )
        self.assertEqual(result["session_date"], "2026-12-18")
        self.assertEqual(result["snapshot_phase"], "intraday")
        self.assertEqual(result["daily_as_of"], "2026-12-17")
        self.assertTrue(requested)
        self.assertEqual(set(end_dates), {"2026-12-17"})

    def test_missing_factory_is_fail_closed_and_disclosed(self) -> None:
        normalized = be.normalize_snapshot(_snapshot_frame(daily_mode=True))
        result = self._run("volume_breakout", normalized)
        self.assertEqual(result["candidates"], [])
        self.assertTrue(
            any("daily_enrich_skipped" in note for note in result["degradation"])
        )

    def test_theme_heat_actual_input_shifts_pure_score_by_weight(self) -> None:
        """板块热度 40 vs 85：纯分差 = 45 × theme 权重（balanced_alpha 2.25）。"""
        scores = {}
        for heat in (40.0, 85.0):
            normalized = be.normalize_snapshot(_snapshot_frame(daily_mode=False))
            heat_column = pd.Series(float("nan"), index=normalized.index)
            heat_column[normalized["code"] == "600002"] = heat
            normalized = normalized.assign(board_heat_score=heat_column)
            result = self._run("balanced_alpha", normalized)
            candidate = next(
                item for item in result["candidates"] if item["code"] == "600002"
            )
            scores[heat] = candidate["screen_score"]
        self.assertAlmostEqual(scores[85.0] - scores[40.0], 2.25, places=3)

    def test_theme_heat_neutral_is_disclosed_when_input_missing(self) -> None:
        normalized = be.normalize_snapshot(_snapshot_frame(daily_mode=False))
        result = self._run("capital_heat", normalized)
        self.assertTrue(
            any("theme_heat_neutral" in note for note in result["degradation"])
        )

    def test_theme_heat_survives_persist_and_recompute(self) -> None:
        """screen→persist→recompute：实测热度输入在复算中保持同分同序。"""

        def _store(frame: pd.DataFrame) -> Dict[str, Any]:
            columns = [
                column
                for column in be.SNAPSHOT_STORE_COLUMNS
                if column in frame.columns
            ]
            return {
                "columns": columns,
                "rows": [
                    [be._json_safe(row.get(column)) for column in columns]
                    for _, row in frame[columns].iterrows()
                ],
                "source": "eastmoney_clist",
            }

        normalized = be.normalize_snapshot(_snapshot_frame(daily_mode=False))
        heat = pd.Series(float("nan"), index=normalized.index)
        heat[normalized["code"] == "600001"] = 85.0
        heat[normalized["code"] == "600002"] = 40.0
        normalized = normalized.assign(board_heat_score=heat)
        live = self._run("balanced_alpha", normalized)
        replay = self._run(
            "balanced_alpha", be.restore_snapshot_frame(_store(normalized))
        )
        self.assertEqual(
            [(c["code"], c["screen_score"]) for c in live["candidates"]],
            [(c["code"], c["screen_score"]) for c in replay["candidates"]],
        )
        # 旧无热度 run（store 无热度列）复算仍为中性口径，不报错。
        plain = be.normalize_snapshot(_snapshot_frame(daily_mode=False))
        replay_plain = self._run(
            "balanced_alpha", be.restore_snapshot_frame(_store(plain))
        )
        self.assertTrue(
            any("theme_heat_neutral" in note for note in replay_plain["degradation"])
        )


class DailyEnrichCapFreezeTestCase(unittest.TestCase):
    """日线富化上限冻结到 params 并在重放复用（#182 review 修复）。

    live 以配置的非默认 cap 运行：params 冻结实际应用值，存储的 daily
    输入即为该 cap 下的精确入围；配置变更后的重放使用冻结值，输入、排序
    与诊断与 live 一致。无该键的 #180 旧记录按引擎默认（100）重放。
    """

    _FEATURE_CODES = ["600001", "600005", "600002", "600010", "600009"]

    def _frozen_service(self, config: Any, db: Any) -> Any:
        from src.services.screening import service as screening_service

        service = screening_service.BuiltinScreeningService(config, db_manager=db)

        def fake_factory(_self):
            def factory(session_date: str) -> Any:
                def fetch(codes: list[str]) -> Dict[str, Dict[str, Any]]:
                    # 真实 fetcher 只返回请求代码的特征：cap 界定精确入围。
                    features = _daily_features_fixture(session_date, list(codes))
                    return features

                return fetch

            return factory

        factory_patcher = patch.object(
            screening_service.BuiltinScreeningService,
            "_daily_fetch_factory",
            fake_factory,
        )
        factory_patcher.start()
        self.addCleanup(factory_patcher.stop)
        return service

    def _open_db(self, tmp_dir: Any):
        from pathlib import Path

        from src.storage import DatabaseManager

        DatabaseManager.reset_instance()
        return DatabaseManager(f"sqlite:///{Path(tmp_dir) / 'cap-freeze.db'}")

    def _run_frozen(self, db: Any, cap: int) -> Dict[str, Any]:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        from src.services.screening import service as screening_service

        try:
            config = Config(
                screening_builtin_enabled=True,
                enabled_markets=("cn",),
                screening_daily_enrich_max_candidates=cap,
            )
            service = self._frozen_service(config, db)
            frozen_session = {
                "fetched_at": datetime(
                    2026, 12, 19, 10, 31, tzinfo=ZoneInfo("Asia/Shanghai")
                )
            }
            with (
                patch.object(
                    screening_service,
                    "resolve_snapshot_session",
                    return_value=dict(frozen_session),
                ),
                patch.object(
                    screening_service,
                    "_fetch_snapshot_frame",
                    return_value=_snapshot_frame(daily_mode=True),
                ),
            ):
                return service.screen(max_results=20, strategy="volume_breakout")
        finally:
            DatabaseManager.reset_instance()

    def test_nondefault_cap_frozen_inputs_and_replay_survive_config_change(self) -> None:
        import tempfile

        from src.services.screening import service as screening_service

        with tempfile.TemporaryDirectory() as tmp_dir:
            db = self._open_db(tmp_dir)
            live = self._run_frozen(db, cap=2)
            self.assertTrue(live["persisted"])
            self.assertTrue(live["daily_enriched"])
            db = self._open_db(tmp_dir)
            try:
                svc = screening_service.BuiltinScreeningService(
                    Config(screening_builtin_enabled=True), db_manager=db
                )
                stored = svc._ensure_repo().get(live["run_id"])
                payload = svc._ensure_repo().get_snapshot_payload(live["run_id"])
            finally:
                DatabaseManager.reset_instance()
            # 非默认 cap 冻结进 params。
            self.assertEqual(stored["params"]["daily_enrich_max_candidates"], 2)
            # 存储的 daily 输入恰为 cap 界定的精确入围（非全量合格队列）。
            stored_features = (payload or {}).get("daily", {}).get("features", {})
            self.assertGreaterEqual(len(stored_features), 1)
            self.assertLessEqual(len(stored_features), 2)

            # 配置 cap 变更（放大到 5）：重放仍用冻结 cap，输入/排序/诊断一致。
            db = self._open_db(tmp_dir)
            try:
                replayer = screening_service.BuiltinScreeningService(
                    Config(
                        screening_builtin_enabled=True,
                        enabled_markets=("cn",),
                        screening_daily_enrich_max_candidates=5,
                    ),
                    db_manager=db,
                )
                replay = replayer.recompute_run(live["run_id"])
            finally:
                DatabaseManager.reset_instance()
            self.assertIsNotNone(replay)
            self.assertEqual(
                [(c["code"], c["final_score"]) for c in replay["candidates"]],
                [(c["code"], c["final_score"]) for c in live["candidates"]],
            )
            self.assertEqual(replay["daily_as_of"], live["daily_as_of"])
            self.assertEqual(replay["daily_enrich_count"], live["daily_enrich_count"])
            live_enrich_notes = [
                note for note in live["degradation"] if note.startswith("daily_enrich:")
            ]
            replay_enrich_notes = [
                note
                for note in replay["degradation"]
                if note.startswith("daily_enrich:")
            ]
            self.assertEqual(live_enrich_notes, replay_enrich_notes)

    def test_legacy_record_without_cap_key_replays_with_engine_default(self) -> None:
        """#180 旧记录（params 无 cap 键）按引擎默认重放，历史仍可读。"""
        import json
        import tempfile

        from src.storage import DatabaseManager, ScreeningRun
        from src.services.screening import service as screening_service

        with tempfile.TemporaryDirectory() as tmp_dir:
            db = self._open_db(tmp_dir)
            live = self._run_frozen(db, cap=2)
            db = self._open_db(tmp_dir)
            try:
                # 模拟 #180 旧记录：params 无 daily_enrich_max_candidates 键。
                with db.session_scope() as session:
                    row = session.get(ScreeningRun, live["run_id"])
                    self.assertIsNotNone(row)
                    params = json.loads(row.params_json)
                    params.pop("daily_enrich_max_candidates", None)
                    row.params_json = json.dumps(params, ensure_ascii=False)
                replay = screening_service.BuiltinScreeningService(
                    Config(screening_builtin_enabled=True), db_manager=db
                ).recompute_run(live["run_id"])
            finally:
                DatabaseManager.reset_instance()
            self.assertIsNotNone(replay)
            self.assertEqual(
                [c["code"] for c in replay["candidates"]],
                [c["code"] for c in live["candidates"]],
            )
            self.assertEqual(replay["daily_as_of"], live["daily_as_of"])

    def test_daily_fetch_requests_full_feature_window(self) -> None:
        """真实 SQLite 短窗口（如 30 根）不再抑制供应商补齐：min_records=61。"""
        import tempfile
        from datetime import datetime
        from pathlib import Path
        from zoneinfo import ZoneInfo

        from src.storage import DatabaseManager
        from src.services.screening import service as screening_service

        captured: Dict[str, Any] = {}

        def fake_load_history_df(code, days=60, target_date=None, **kwargs):
            captured["days"] = days
            captured["min_records"] = kwargs.get("min_records")
            return None, "none"

        with tempfile.TemporaryDirectory() as tmp_dir:
            DatabaseManager.reset_instance()
            db = DatabaseManager(f"sqlite:///{Path(tmp_dir) / 'min-records.db'}")
            try:
                config = Config(
                    screening_builtin_enabled=True, enabled_markets=("cn",)
                )
                service = screening_service.BuiltinScreeningService(
                    config, db_manager=db
                )
                frozen_session = {
                    "fetched_at": datetime(
                        2026, 12, 19, 10, 31, tzinfo=ZoneInfo("Asia/Shanghai")
                    )
                }
                with (
                    patch.object(
                        screening_service,
                        "resolve_snapshot_session",
                        return_value=dict(frozen_session),
                    ),
                    patch.object(
                        screening_service,
                        "_fetch_snapshot_frame",
                        return_value=_snapshot_frame(daily_mode=True),
                    ),
                    patch(
                        "src.services.history_loader.load_history_df",
                        side_effect=fake_load_history_df,
                    ),
                ):
                    result = service.screen(
                        max_results=20, strategy="volume_breakout"
                    )
                self.assertEqual(captured["min_records"], 61)
                self.assertEqual(captured["days"], 120)
                # 特征全部缺失按 fail-closed 资格披露，不伪装成功候选。
                self.assertEqual(result["candidates"], [])
                self.assertTrue(
                    any(
                        note.startswith("daily_enrich:")
                        for note in result["degradation"]
                    )
                )
            finally:
                DatabaseManager.reset_instance()


class ObservationBoundDailyHistoryTestCase(unittest.TestCase):
    """日线历史以行级观测时钟为界，不随抓取墙钟后移（#165 时点约束）。

    同一盘中观测（周五 14:30）的快照，14:30 抓取与 17:00 盘后抓取必须
    得到同一日线 as-of 与同一候选集合；盘后墙钟不得泄漏当日收盘 bar。
    观测已过收盘（>=15:00）的会话日线使用不受影响（既有用例覆盖）。
    """

    def _run(self, fetched_at: str, now: Any) -> Dict[str, Any]:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        intraday = datetime(2026, 12, 18, 14, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
        normalized = be.normalize_snapshot(
            _snapshot_frame(daily_mode=True, quote_time=intraday)
        )

        def factory(as_of: str) -> Any:
            def fetch(codes: list[str]) -> Dict[str, Dict[str, Any]]:
                return _daily_features_fixture(as_of, list(codes))

            return fetch

        return be.run_screen(
            normalized,
            max_results=20,
            snapshot_source="eastmoney_clist",
            enabled_markets=("cn",),
            snapshot_fetched_at=fetched_at,
            now=now,
            strategy="volume_breakout",
            daily_fetch_factory=factory,
        )

    def test_afterhours_fetch_keeps_intraday_daily_bound(self) -> None:
        intraday = self._run(
            "2026-12-18T14:30:00+08:00", pd.Timestamp("2026-12-18T14:30:00+08:00")
        )
        afterhours = self._run(
            "2026-12-18T17:00:00+08:00", pd.Timestamp("2026-12-18T17:00:00+08:00")
        )
        # 同一观测快照：盘后抓取不改变日线 as-of（仍为周四 2026-12-17）。
        self.assertEqual(intraday["daily_as_of"], "2026-12-17")
        self.assertEqual(afterhours["daily_as_of"], "2026-12-17")
        self.assertEqual(
            [(c["code"], c["final_score"]) for c in intraday["candidates"]],
            [(c["code"], c["final_score"]) for c in afterhours["candidates"]],
        )
        self.assertEqual(
            intraday["daily_enrich_count"], afterhours["daily_enrich_count"]
        )


if __name__ == "__main__":
    unittest.main()
