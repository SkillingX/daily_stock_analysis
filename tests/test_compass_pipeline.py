# -*- coding: utf-8 -*-
"""Tests for P2 PR-B4: compass rewriter wiring in the pipeline guardrail chain."""

from __future__ import annotations

import os
import sys
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.analyzer import AnalysisResult
from src.core.pipeline import StockAnalysisPipeline
from src.services.compass.engine import EngineOutput


def _result(**overrides: object) -> AnalysisResult:
    base: dict[str, object] = {
        "code": "600519",
        "name": "贵州茅台",
        "sentiment_score": 62,
        "trend_prediction": "看多",
        "operation_advice": "买入",
        "decision_type": "buy",
        "action": "buy",
    }
    base.update(overrides)
    return AnalysisResult(**base)  # type: ignore[arg-type]


def _engine_output(**overrides: object) -> EngineOutput:
    base: dict[str, object] = {
        "l0": "weekly_bull",
        "l1": "annual_bull",
        "l2": "alive",
        "l3": "healthy",
        "phase": "trend_expanding",
        "observe_horizon": "1w",
        "position_filter": "full",
        "weekly_ema50": 100.0,
        "weekly_ema200": 90.0,
        "weekly_sample_size": 120,
        "daily_sample_size": 300,
        "ema20": 101.0,
        "ema50": 100.0,
        "ema100": 95.0,
        "ema200": 90.0,
        "rsi14": 55.0,
        "slope_ema20_10d": 0.5,
        "slope_ema50_20d": 0.3,
        "slope_ema200_40d": 0.1,
        "last_close": 102.0,
        "cross_ema20_ema50": "above",
    }
    base.update(overrides)
    return EngineOutput(**base)  # type: ignore[arg-type]


def _daily_closes(last_bar: date) -> pd.Series:
    dates = pd.date_range(end=pd.Timestamp(last_bar), periods=60, freq="B")
    return pd.Series(range(60), index=dates, dtype=float, name="close")


def _make_pipeline(*, compass_enabled: bool, snapshot_write: bool = True) -> StockAnalysisPipeline:
    pipeline = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    pipeline.config = SimpleNamespace(
        compass_enabled=compass_enabled,
        report_language="zh",
    )
    pipeline.fetcher_manager = MagicMock()
    pipeline.compass_snapshot_write = snapshot_write
    pipeline.analysis_skills = None
    return pipeline


class TestCompassDisabled:
    def test_noop_when_disabled(self) -> None:
        pipeline = _make_pipeline(compass_enabled=False)
        result = _result()
        with patch("src.services.compass.fetcher.fetch_for_compass") as fetch_mock:
            pipeline._apply_midterm_compass(
                result, "600519", prior_softened=False, prior_suppressed=False
            )
        fetch_mock.assert_not_called()
        assert result.midtrend_compass is None
        assert result.action == "buy"


class TestExcludedCodes:
    def test_market_code_skipped(self) -> None:
        pipeline = _make_pipeline(compass_enabled=True)
        result = _result(code="MARKET")
        with patch("src.services.compass.fetcher.fetch_for_compass") as fetch_mock:
            pipeline._apply_midterm_compass(
                result, "MARKET", prior_softened=False, prior_suppressed=False
            )
        fetch_mock.assert_not_called()
        assert result.midtrend_compass is None


class TestRewriterRunsInChain:
    def _run_helper(
        self,
        engine: EngineOutput,
        *,
        result: AnalysisResult,
        last_bar: date,
        code: str = "600519",
        prior_softened: bool = False,
    ) -> AnalysisResult:
        pipeline = _make_pipeline(compass_enabled=True)
        daily = _daily_closes(last_bar)
        weekly = pd.Series([1.0, 2.0], index=pd.date_range("2024-01-05", periods=2, freq="W-FRI"))
        # infer_bar_status 依赖当前时刻；测试中固定为 closed（15:30 后真实行为），
        # 盘中场景由 test_intraday_bar_blocks_buy 单独打桩。
        with patch(
            "src.services.compass.fetcher.fetch_for_compass",
            return_value=(daily, weekly, "mock"),
        ), patch(
            "src.services.compass.engine.compute", return_value=engine
        ), patch(
            "src.services.compass.rewriter.infer_bar_status", return_value="closed"
        ):
            pipeline._apply_midterm_compass(
                result, code, prior_softened=prior_softened, prior_suppressed=False
            )
        return result

    def test_weekly_bear_rewrites_buy_to_watch(self) -> None:
        result = self._run_helper(
            _engine_output(l0="weekly_bear", phase="trend_holding"),
            result=_result(),
            last_bar=date.today() - timedelta(days=1),
        )
        assert result.action == "watch"
        assert result.decision_type == "hold"
        assert result.operation_advice == "观望"
        assert result.midtrend_compass is not None
        assert result.midtrend_compass["final_action"] == "watch"
        assert "weekly_bear_buy_blocked" in result.midtrend_compass["action_reason_codes"]
        assert result.midtrend_compass["bar_status"] == "closed"

    def test_intraday_bar_blocks_buy(self) -> None:
        pipeline = _make_pipeline(compass_enabled=True)
        daily = _daily_closes(date.today())
        weekly = pd.Series([1.0, 2.0], index=pd.date_range("2024-01-05", periods=2, freq="W-FRI"))
        result = _result()
        with patch(
            "src.services.compass.fetcher.fetch_for_compass",
            return_value=(daily, weekly, "mock"),
        ), patch(
            "src.services.compass.engine.compute", return_value=_engine_output()
        ), patch(
            "src.services.compass.rewriter.infer_bar_status",
            return_value="intraday_unconfirmed",
        ):
            pipeline._apply_midterm_compass(
                result, "600519", prior_softened=False, prior_suppressed=False
            )
        assert result.action == "watch"
        assert "intraday_unconfirmed_buy_blocked" in (
            result.midtrend_compass["action_reason_codes"]
        )

    def test_no_rewrite_leaves_result_fields_untouched(self) -> None:
        # Clean bull state + buy draft: no hard rule fires, so the original
        # eight-state fields must NOT be clobbered by the 3-state mapping.
        result = self._run_helper(
            _engine_output(),
            result=_result(),
            last_bar=date.today() - timedelta(days=1),
        )
        assert result.action == "buy"
        assert result.decision_type == "buy"
        assert result.operation_advice == "买入"
        # Snapshot still records the evaluation for cron audit.
        assert result.midtrend_compass is not None
        assert result.midtrend_compass["final_action"] == "buy"

    def test_sell_side_rewrite_writes_investment_conclusion(self) -> None:
        result = _result(
            action="watch", operation_advice="观望", decision_type="hold",
            investment_conclusion={"action": "观察"},
        )
        self._run_helper(
            _engine_output(l1="annual_bear", l3="cooling", phase="trend_holding"),
            result=result,
            last_bar=date.today() - timedelta(days=1),
        )
        assert result.action == "sell"
        assert result.decision_type == "sell"
        assert result.investment_conclusion["action"] == "止损"
        assert "l1_l2_bear_sell_default" in result.midtrend_compass["action_reason_codes"]

    def test_passthrough_reason_recorded(self) -> None:
        result = self._run_helper(
            _engine_output(),
            result=_result(action="watch", operation_advice="观望", decision_type="hold"),
            last_bar=date.today() - timedelta(days=1),
            prior_softened=True,
        )
        # Draft watch + clean state + prior market guardrail softening.
        assert result.midtrend_compass["action_reason_codes"] == [
            "market_guardrail_softened"
        ]

    def test_fetch_failure_passes_through(self) -> None:
        pipeline = _make_pipeline(compass_enabled=True)
        result = _result()
        with patch(
            "src.services.compass.fetcher.fetch_for_compass",
            side_effect=RuntimeError("network down"),
        ):
            pipeline._apply_midterm_compass(
                result, "600519", prior_softened=False, prior_suppressed=False
            )
        assert result.action == "buy"
        assert result.midtrend_compass is None

    def test_insufficient_bars_skips_quietly(self) -> None:
        pipeline = _make_pipeline(compass_enabled=True)
        result = _result()
        daily = _daily_closes(date.today() - timedelta(days=1)).iloc[:10]
        weekly = pd.Series(dtype=float)
        with patch(
            "src.services.compass.fetcher.fetch_for_compass",
            return_value=(daily, weekly, "mock"),
        ):
            pipeline._apply_midterm_compass(
                result, "600519", prior_softened=False, prior_suppressed=False
            )
        assert result.midtrend_compass is None
        assert result.action == "buy"


class TestHistorySnapshotPersistsMidtrendCompass:
    def _snapshot(
        self, *, snapshot_write: bool, compass: dict | None
    ) -> dict:
        pipeline = _make_pipeline(compass_enabled=True, snapshot_write=snapshot_write)
        return pipeline._build_context_snapshot(
            enhanced_context={},
            news_content=None,
            realtime_quote=None,
            midtrend_compass=compass,
        )

    def test_cron_path_persists(self) -> None:
        compass = {"code": "600519", "final_action": "watch"}
        snapshot = self._snapshot(snapshot_write=True, compass=compass)
        assert snapshot["midtrend_compass"] == compass

    def test_web_manual_path_does_not_persist(self) -> None:
        compass = {"code": "600519", "final_action": "watch"}
        snapshot = self._snapshot(snapshot_write=False, compass=compass)
        assert "midtrend_compass" not in snapshot

    def test_cron_without_compass_result_leaves_key_absent(self) -> None:
        snapshot = self._snapshot(snapshot_write=True, compass=None)
        assert "midtrend_compass" not in snapshot


class TestGuardSoftenedSellCoherence:
    """Issue #172 review: after a real guard-softened watch is downgraded to
    sell by the Compass, the same decision fields stay coherent across the
    result, its dashboard and the actionable core conclusion."""

    def _guard_softened_result(self) -> AnalysisResult:
        from src.daily_market_context_guardrail import (
            apply_daily_market_context_guardrail,
        )

        result = AnalysisResult(
            code="600519",
            name="贵州茅台",
            sentiment_score=81,
            trend_prediction="看多",
            operation_advice="立即买入并积极加仓",
            decision_type="buy",
            confidence_level="高",
            report_language="zh",
            action="buy",
            action_label="买入",
            dashboard={
                "sentiment_score": 81,
                "operation_advice": "立即买入并积极加仓",
                "decision_type": "buy",
                "action": "buy",
                "action_label": "买入",
                "core_conclusion": {
                    "one_sentence": "立即买入并积极加仓",
                    "position_advice": {"no_position": "买入", "has_position": "加仓"},
                },
                "battle_plan": {
                    "position_strategy": {
                        "suggested_position": "满仓买入",
                        "entry_plan": "突破后立即买入",
                        "risk_control": "回踩继续加仓",
                    },
                },
                "phase_decision": {"data_limitations": []},
            },
        )
        adjustments = apply_daily_market_context_guardrail(
            result,
            daily_market_context={
                "region": "cn",
                "trade_date": "2026-06-06",
                "summary": "大盘退潮，高风险，建议观望，仓位上限30%。",
                "risk_tags": ["high_risk", "low_position_cap"],
            },
            report_language="zh",
        )
        assert "daily_market_context_buy_softened" in adjustments
        assert result.action == "watch"
        return result

    def _run_compass(self, result: AnalysisResult) -> AnalysisResult:
        pipeline = _make_pipeline(compass_enabled=True, snapshot_write=True)
        daily = _daily_closes(date.today() - timedelta(days=1))
        weekly = pd.Series(
            [1.0, 2.0], index=pd.date_range("2024-01-05", periods=2, freq="W-FRI")
        )
        # Row 11: annual bear + alive segment + closed bar downgrades watch to sell.
        engine = _engine_output(
            l0="weekly_bear",
            l1="annual_bear",
            l2="alive",
            l3="alive_rhythm",
            phase="trend_holding",
        )
        with patch(
            "src.services.compass.fetcher.fetch_for_compass",
            return_value=(daily, weekly, "mock"),
        ), patch(
            "src.services.compass.engine.compute", return_value=engine
        ), patch(
            "src.services.compass.rewriter.infer_bar_status", return_value="closed"
        ):
            pipeline._apply_midterm_compass(
                result,
                "600519",
                prior_softened=True,
                prior_suppressed=False,
            )
        return result

    def test_compass_only_sell_keeps_position_fields_unguarded(self) -> None:
        """Issue #172 review scope: a Compass sell rewrite without market
        guardrail evidence still updates the top-level decision fields and the
        actionable core sentence, but never rewrites held-position guidance or
        the suggested-position field (watch/unguarded prose stays)."""
        result = AnalysisResult(
            code="600519",
            name="贵州茅台",
            sentiment_score=62,
            trend_prediction="看多",
            operation_advice="观望",
            decision_type="hold",
            report_language="zh",
            action="watch",
            action_label="观望",
            dashboard={
                "sentiment_score": 62,
                "operation_advice": "观望",
                "decision_type": "hold",
                "action": "watch",
                "action_label": "观望",
                "core_conclusion": {
                    "one_sentence": "观望",
                    "position_advice": {
                        "no_position": "大盘环境偏谨慎，暂不开新仓，等待风险缓解或确认信号。",
                        "has_position": "仅保留小仓观察，暂不扩大仓位；若跌破风控位优先降低仓位。",
                    },
                },
                "battle_plan": {
                    "position_strategy": {
                        "suggested_position": "小仓/低仓位",
                        "entry_plan": "大盘环境偏谨慎，暂不开新仓，等待风险缓解或确认信号。",
                        "risk_control": "大盘风险未缓解前不扩大仓位，严格控制回撤。",
                    },
                },
                "phase_decision": {"data_limitations": []},
            },
        )
        pipeline = _make_pipeline(compass_enabled=True, snapshot_write=True)
        daily = _daily_closes(date.today() - timedelta(days=1))
        weekly = pd.Series(
            [1.0, 2.0], index=pd.date_range("2024-01-05", periods=2, freq="W-FRI")
        )
        engine = _engine_output(
            l0="weekly_bear",
            l1="annual_bear",
            l2="alive",
            l3="alive_rhythm",
            phase="trend_holding",
        )
        with patch(
            "src.services.compass.fetcher.fetch_for_compass",
            return_value=(daily, weekly, "mock"),
        ), patch(
            "src.services.compass.engine.compute", return_value=engine
        ), patch(
            "src.services.compass.rewriter.infer_bar_status", return_value="closed"
        ):
            pipeline._apply_midterm_compass(
                result,
                "600519",
                prior_softened=False,
                prior_suppressed=False,
            )

        # top-level decision fields and actionable core still follow the sell
        assert result.action == "sell"
        assert result.decision_type == "sell"
        assert result.operation_advice == "卖出"
        assert result.dashboard["operation_advice"] == "卖出"
        assert result.dashboard["decision_type"] == "sell"
        assert result.dashboard["core_conclusion"]["one_sentence"] == "卖出"

        # instruction-only fields stay untouched without guardrail evidence
        position_advice = result.dashboard["core_conclusion"]["position_advice"]
        assert position_advice["has_position"] == (
            "仅保留小仓观察，暂不扩大仓位；若跌破风控位优先降低仓位。"
        )
        position_strategy = result.dashboard["battle_plan"]["position_strategy"]
        assert position_strategy["suggested_position"] == "小仓/低仓位"

    def test_guard_softened_watch_downgrades_to_coherent_sell(self) -> None:
        result = self._run_compass(self._guard_softened_result())

        # final action fields
        assert result.action == "sell"
        assert result.action_label == "卖出"
        assert result.operation_advice == "卖出"
        assert result.decision_type == "sell"

        # dashboard mirrors the final action
        dashboard = result.dashboard
        assert dashboard["operation_advice"] == "卖出"
        assert dashboard["decision_type"] == "sell"
        assert dashboard["action"] == "sell"
        assert dashboard["action_label"] == "卖出"

        # actionable core conclusion no longer says 观望
        assert dashboard["core_conclusion"]["one_sentence"] != "观望"
        assert "卖出" in dashboard["core_conclusion"]["one_sentence"]

        # held-position guidance and the suggested-position field agree with
        # the real sell; no-new-entry guidance stays for empty accounts
        position_advice = dashboard["core_conclusion"]["position_advice"]
        assert position_advice["has_position"] == "按卖出信号卖出离场。"
        assert position_advice["no_position"] == "大盘环境偏谨慎，暂不开新仓，等待风险缓解或确认信号。"
        position_strategy = dashboard["battle_plan"]["position_strategy"]
        assert position_strategy["suggested_position"] == "卖出离场/空仓"

        # original guard evidence is preserved in the audit snapshot
        compass = result.midtrend_compass
        assert compass is not None
        assert compass["initial_action"] == "watch"
        assert compass["final_action"] == "sell"
        limitations = dashboard["phase_decision"]["data_limitations"]
        assert limitations == ["大盘环境偏谨慎/高风险，已软化激进买入建议。"]

    def test_compass_watch_passthrough_keeps_guarded_dashboard_coherent(self) -> None:
        """When the Compass does not change the guarded watch, the dashboard
        written by the guard stays coherent (no stale buy anywhere)."""
        result = self._guard_softened_result()
        pipeline = _make_pipeline(compass_enabled=True, snapshot_write=True)
        daily = _daily_closes(date.today() - timedelta(days=1))
        weekly = pd.Series(
            [1.0, 2.0], index=pd.date_range("2024-01-05", periods=2, freq="W-FRI")
        )
        engine = _engine_output(
            l0="weekly_bull", l1="annual_bull", l2="alive", l3="healthy",
            phase="trend_expanding",
        )
        with patch(
            "src.services.compass.fetcher.fetch_for_compass",
            return_value=(daily, weekly, "mock"),
        ), patch(
            "src.services.compass.engine.compute", return_value=engine
        ), patch(
            "src.services.compass.rewriter.infer_bar_status", return_value="closed"
        ):
            pipeline._apply_midterm_compass(
                result,
                "600519",
                prior_softened=True,
                prior_suppressed=False,
            )
        assert result.action == "watch"
        assert result.dashboard["operation_advice"] == "观望"
        assert result.dashboard["decision_type"] == "hold"
        assert result.dashboard["action"] == "watch"
        assert result.dashboard["core_conclusion"]["one_sentence"] == "观望"
        assert result.midtrend_compass["final_action"] == "watch"
        # prior_softened audit marker fires exactly once for the guard softening
        assert result.midtrend_compass["action_reason_codes"] == [
            "market_guardrail_softened"
        ]
