# -*- coding: utf-8 -*-
"""Issue #170：Agent 只读工具输出的零值/缺失/无定义语义。

- get_volume_analysis：量价相关系数与量比在不可计算时为 null，其余指标保留；
- get_daily_history：导出记录中的非有限指标为 null，有效零量比保留，
  缺失量比不回填 1.0。
"""

import pandas as pd
import pytest

from src.agent.tools import analysis_tools, data_tools
from src.services import history_loader

STOCK_CODE = "600519"


@pytest.fixture()
def serve_history(monkeypatch):
    def _serve(closes, volumes, source="db_cache") -> None:
        df = pd.DataFrame(
            {
                "open": closes,
                "high": closes,
                "low": closes,
                "close": closes,
                "volume": volumes,
                "date": pd.date_range("2026-11-16", periods=len(closes), freq="B").date,
            }
        )
        monkeypatch.setattr(
            history_loader,
            "load_history_df",
            lambda stock_code, days=60, target_date=None: (df, source),
        )

    return _serve


@pytest.mark.parametrize(("closes", "volumes", "correlation"), [
    ([10, 11, 12, 13, 14, 15], [0] * 6, None),
    ([10.2] * 6, [10, 20, 30, 40, 50, 60], None),
    ([10, 11, 12, 13, 14, 15], [10, 20, 30, 40, 50, 60], 1.0),
])
def test_volume_analysis_corr_and_other_metrics(serve_history, closes, volumes, correlation):
    serve_history(closes, volumes)

    result = analysis_tools._handle_get_volume_analysis(STOCK_CODE, days=6)

    assert result["volume_price_corr"] == correlation
    assert result["latest_volume"] == volumes[-1]
    assert result["avg_volume_5d"] == sum(volumes[-5:]) / 5
    assert result["high_volume_days"] == 0
    assert result["pattern"]


def test_volume_analysis_missing_latest_volume_reads_as_absent(serve_history):
    serve_history([10, 11, 12, 13, 14, 15], [10, 20, 30, 40, 50, None])

    result = analysis_tools._handle_get_volume_analysis(STOCK_CODE, days=6)

    assert result["latest_volume"] is None
    assert result["volume_ratio_vs_5d"] is None
    # 相关性在剩余有效量价对上照常计算（有效数据不因一处缺失丢弃）。
    assert result["volume_price_corr"] == 1.0
    assert result["pattern"]


def test_volume_analysis_zero_volume_keeps_zero_avg(serve_history):
    serve_history([10] * 6, [0] * 6)

    result = analysis_tools._handle_get_volume_analysis(STOCK_CODE, days=6)

    assert result["latest_volume"] == 0
    assert result["avg_volume_5d"] == 0


def test_volume_analysis_overflow_trend_pct_is_unavailable(serve_history):
    """5×1e-300 vs 5×1e300 的五日趋势比值溢出：不得标「放量」或输出 inf。"""
    serve_history([10] * 10, [1e-300] * 5 + [1e300] * 5)

    result = analysis_tools._handle_get_volume_analysis(STOCK_CODE, days=10)

    assert result["volume_trend_pct"] is None
    assert result["volume_trend"] == "量能不可核实"


def test_volume_analysis_truthful_zero_recent_keeps_negative_pct(serve_history):
    """近期真零对正基线：-100% 仍为有限测量，不被不可核实吞掉。"""
    serve_history([10] * 10, [100.0] * 5 + [0.0] * 5)

    result = analysis_tools._handle_get_volume_analysis(STOCK_CODE, days=10)

    assert result["volume_trend_pct"] == -100.0
    assert result["volume_trend"] == "缩量"
    assert result["volume_ratio_vs_5d"] is None


def test_volume_analysis_unavailable_comparison_baseline_not_stable(serve_history):
    # 近 5 日与更早 5 日均为零量：对比基线为零，趋势不可核实，不得报「量能平稳」。
    serve_history([10] * 20, [0] * 20)

    result = analysis_tools._handle_get_volume_analysis(STOCK_CODE, days=20)

    assert result["volume_trend"] == "量能不可核实"
    assert result["volume_trend_pct"] is None


def test_volume_analysis_single_observation_cannot_label_five_day_trend(serve_history):
    # 近 5 日 [None,None,None,None,200]：单观测不得产出五日「放量 +100%」。
    closes = [10.0] * 20
    volumes = [100.0] * 5 + [None] * 10 + [None, None, None, None, 200.0]
    serve_history(closes, volumes)

    result = analysis_tools._handle_get_volume_analysis(STOCK_CODE, days=20)

    assert result["volume_trend"] == "量能不可核实"
    assert result["volume_trend_pct"] is None
    # 有效历史量价对的相关性照常保留。
    assert result["volume_price_corr"] is None or isinstance(
        result["volume_price_corr"], float
    )


def test_volume_analysis_measured_stable_trend_still_reported(serve_history):
    # 正基线 + 平稳量：实测的「量能平稳」保留。
    serve_history([10] * 10, [100] * 10)

    result = analysis_tools._handle_get_volume_analysis(STOCK_CODE, days=10)

    assert result["volume_trend"] == "量能平稳"
    assert result["volume_trend_pct"] == 0.0


def test_volume_analysis_no_directional_divergence_without_valid_observations(serve_history):
    # 全下跌窗口（无上涨日观测）：不得伪造方向性背离。
    closes = [15.0, 14.0, 13.0, 12.0, 11.0, 10.0]
    serve_history(closes, [100, 100, 100, 100, 100, 100])

    result = analysis_tools._handle_get_volume_analysis(STOCK_CODE, days=6)

    assert result["avg_up_day_volume"] is None
    assert result["avg_down_day_volume"] == 100.0
    assert result["pattern"] == "量价关系中性"


def test_daily_history_export_maps_nonfinite_to_null(serve_history):
    df = pd.DataFrame(
        {
            "open": [10.0] * 3,
            "high": [10.5] * 3,
            "low": [9.5] * 3,
            "close": [10.0, 11.0, 12.0],
            "volume": [100.0, 0.0, None],
            "volume_ratio": [1.5, 0.0, float("nan")],
            "ma5": [10.0, 10.5, 11.0],
            "date": pd.date_range("2026-11-16", periods=3, freq="B").date,
        }
    )
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(
        history_loader, "load_history_df", lambda stock_code, days=60, target_date=None: (df, "db_cache")
    )
    try:
        result = data_tools._handle_get_daily_history(STOCK_CODE, days=3)
    finally:
        monkeypatch.undo()

    assert "error" not in result
    records = result["data"]
    assert [row["volume"] for row in records] == [100.0, 0.0, None]
    assert [row["volume_ratio"] for row in records] == [1.5, 0.0, None]
    assert all(isinstance(row["date"], str) for row in records)
