# -*- coding: utf-8 -*-
"""Issue #170：趋势分析量比区分「不可核实」「真实零量」与「测量到的量能」。

覆盖 harness replay_170 的 trend 需求（与上游 #2827 语义一致）：
- 前 5 日基线任一缺失/非有限/负样本、或零均量、或当日量缺失：量比 None +
  显式「量能不可核实」，不报「量能正常」、不判缩量；
- 真实零量对正基线：量比 0（可判缩量，保持既有行为）；
- issue #169 的 volume_unverified 哨兵同样显式不可用。
"""

import pandas as pd
import pytest

from src.stock_analyzer import (
    StockTrendAnalyzer,
    TrendAnalysisResult,
    VolumeStatus,
)

UNAVAILABLE = VolumeStatus.UNAVAILABLE


def _result() -> TrendAnalysisResult:
    return TrendAnalysisResult(code="600519")


def _frame(volumes, closes=None) -> pd.DataFrame:
    if closes is None:
        closes = [10.0] * len(volumes)
    frame = pd.DataFrame({"volume": volumes, "close": closes})
    return frame


@pytest.mark.parametrize(
    ("prior", "current", "expected_ratio"),
    [
        (0, 100, None),
        (10, 100, 10.0),
        (10, 0, 0.0),
    ],
    ids=["zero-baseline", "positive-baseline", "genuine-zero-volume"],
)
def test_volume_ratio_distinguishes_unavailable_from_zero(prior, current, expected_ratio):
    result = _result()
    StockTrendAnalyzer()._analyze_volume(_frame([prior] * 5 + [current]), result)

    assert result.volume_ratio_5d == expected_ratio
    if expected_ratio is None:
        assert result.volume_status is UNAVAILABLE
        assert "缩量" not in result.volume_trend
        assert "暂无数据" in result.volume_trend
    else:
        assert result.volume_status is not UNAVAILABLE


@pytest.mark.parametrize("baseline", [
    pytest.param([10.0, 10.0, 10.0, float("nan"), 10.0], id="nan-in-baseline"),
    pytest.param([10.0, 10.0, 10.0, None, 10.0], id="missing-in-baseline"),
    pytest.param([float("inf"), 10.0, 10.0, 10.0, 10.0], id="infinite-in-baseline"),
    pytest.param([10.0, 10.0, -5.0, 10.0, 10.0], id="negative-in-baseline"),
    pytest.param([True, 10.0, 10.0, 10.0, 10.0], id="bool-in-baseline"),
])
def test_incomplete_five_day_baseline_is_unavailable(baseline):
    result = _result()
    StockTrendAnalyzer()._analyze_volume(_frame(baseline + [20.0]), result)

    assert result.volume_ratio_5d is None
    assert result.volume_status is UNAVAILABLE
    assert result.volume_status.value != "量能正常"


@pytest.mark.parametrize("latest", [float("nan"), None, float("inf"), -3.0, True])
def test_invalid_latest_volume_is_unavailable(latest):
    result = _result()
    StockTrendAnalyzer()._analyze_volume(_frame([10.0] * 5 + [latest]), result)

    assert result.volume_ratio_5d is None
    assert result.volume_status is UNAVAILABLE


def test_short_history_cannot_report_normal_volume():
    # 具名 5 日量比需要 6 根完整 K 线（5 基线 + 当日）。
    for bars in ([10.0] * 3, [10.0] * 5):
        result = _result()
        StockTrendAnalyzer()._analyze_volume(_frame(bars), result)

        assert result.volume_ratio_5d is None
        assert result.volume_status is UNAVAILABLE

    result = _result()
    StockTrendAnalyzer()._analyze_volume(_frame([10.0] * 6), result)
    assert result.volume_ratio_5d == 1.0
    assert result.volume_status is not UNAVAILABLE


def test_default_result_does_not_claim_a_measured_ratio():
    result = TrendAnalysisResult(code="600519")
    assert result.volume_ratio_5d is None


def test_volume_unverified_attr_is_explicitly_unavailable():
    result = _result()
    frame = _frame([10.0] * 5 + [100.0])
    frame.attrs["volume_unverified"] = True

    StockTrendAnalyzer()._analyze_volume(frame, result)

    assert result.volume_ratio_5d is None
    assert result.volume_status is UNAVAILABLE
    assert result.volume_trend == "成交量数据无法核实"


def test_unavailable_status_scores_neutral_not_normal():
    analyzer = StockTrendAnalyzer()
    result = TrendAnalysisResult(
        code="600519",
        ma5=10.0,
        ma10=9.5,
        ma20=9.0,
        ma60=8.5,
        current_price=10.0,
        volume_status=UNAVAILABLE,
        volume_ratio_5d=None,
    )
    normal = TrendAnalysisResult(
        code="600519",
        ma5=10.0,
        ma10=9.5,
        ma20=9.0,
        ma60=8.5,
        current_price=10.0,
        volume_status=VolumeStatus.NORMAL,
        volume_ratio_5d=1.0,
    )
    analyzer._generate_signal(result)
    analyzer._generate_signal(normal)

    assert result.signal_score < normal.signal_score


@pytest.mark.parametrize("prior_close", [0.0, -5.0])
def test_direction_requires_qualified_prices(prior_close):
    """量能方向必须来自合格价格：前收非正时不得崩溃或伪方向（issue #170 复审）。

    量比本身仍可测量并保留；分类需要方向时，方向价格不合格 → 量维度显式
    不可用，不得输出「量能正常」或按伪方向输出有利的缩量/放量判词。
    """
    closes = [10.0, 10.0, 10.0, 10.0, prior_close, 12.0]
    result = _result()
    StockTrendAnalyzer()._analyze_volume(
        _frame([10.0] * 5 + [100.0], closes=closes), result
    )

    assert result.volume_ratio_5d is None  # 不可用维度不保留测量值（既有契约）
    assert result.volume_status is UNAVAILABLE
    assert "缩量" not in result.volume_trend
    assert "放量" not in result.volume_trend


def test_overflow_volume_ratio_is_unavailable():
    """1e308 / 1e-308 溢出为 inf：有限输入的量比必须有限或缺失。"""
    result = _result()
    StockTrendAnalyzer()._analyze_volume(
        _frame([1e-308] * 5 + [1e308]), result
    )

    assert result.volume_ratio_5d is None
    assert result.volume_status is UNAVAILABLE


def test_qualified_prices_keep_directional_semantics():
    """合格价格下既有方向语义不变（对照组）。"""
    result = _result()
    closes = [10.0, 10.0, 10.0, 10.0, 10.0, 12.0]
    StockTrendAnalyzer()._analyze_volume(
        _frame([10.0] * 5 + [100.0], closes=closes), result
    )

    assert result.volume_status is VolumeStatus.HEAVY_VOLUME_UP
