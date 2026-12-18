# -*- coding: utf-8 -*-
"""Issue #170：analyze_pattern 的放量突破必须有合格成交量。

覆盖 harness replay_170 的 breakout 需求（与上游 #2819 语义一致）：
- 近 6 日量必须完整、有限、非负，且前 5 日均量为正、当日量严格大于 1.5 倍；
- 成交量缺失/无效时只失去突破形态，其余形态保留；
- issue #169 的 volume_unverified 哨兵只作用于携带它的那个窗口。
"""

import pandas as pd
import pytest

from src.agent.tools import analysis_tools
from src.services import history_loader

STOCK_CODE = "600519"


def _candles(closes: list[float]) -> list[list[float]]:
    """普通 K 线：每根开盘取前收，最后 11.0 对 10.0 构成大阳线。"""
    rows: list[list[float]] = []
    open_ = closes[0]
    for close in closes:
        rows.append(
            [
                open_,
                round(max(open_, close) * 1.002, 4),
                round(min(open_, close) * 0.998, 4),
                close,
            ]
        )
        open_ = close
    return rows


def _serve_history(monkeypatch: pytest.MonkeyPatch, rows: list[tuple]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=["open", "high", "low", "close"])
    df["date"] = pd.date_range("2026-01-05", periods=len(df), freq="B").date
    df["volume"] = 1_000_000.0
    monkeypatch.setattr(
        history_loader, "load_history_df", lambda stock_code, days=60, target_date=None: (df, "x")
    )
    return df


def _pattern_names() -> set[str]:
    result = analysis_tools._handle_analyze_pattern(STOCK_CODE)
    assert "error" not in result
    return {p["pattern"] for p in result.get("patterns", [])}


@pytest.mark.parametrize("volumes", [
    pytest.param([False, 100, 100, 100, 100, 140], id="boolean-history"),
    pytest.param([0.1] * 5 + [True], id="boolean-today"),
    pytest.param([100] * 5 + [float("inf")], id="infinite-today"),
    pytest.param([100] * 5 + [float("nan")], id="nan-today"),
    pytest.param([100] * 5 + [pd.NA], id="missing-today"),
    pytest.param([float("-inf")] + [100] * 4 + [200], id="infinite-history"),
    pytest.param([float("nan")] + [100] * 4 + [200], id="incomplete-history"),
    pytest.param(["bad"] + [100] * 4 + [200], id="malformed-history"),
    pytest.param([-100] + [100] * 4 + [200], id="negative-history"),
    pytest.param([0] * 5 + [1], id="zero-baseline"),
])
def test_invalid_volume_omits_only_the_breakout(monkeypatch, volumes):
    df = _serve_history(monkeypatch, _candles([10.0] * 20 + [11.0]))
    df["volume"] = [100] * 15 + volumes

    result = analysis_tools._handle_analyze_pattern(STOCK_CODE)
    names = {p["pattern"] for p in result["patterns"]}
    assert "放量突破20日高点" not in names
    assert "大阳线" in names


def test_missing_volume_column_omits_the_breakout(monkeypatch):
    df = _serve_history(monkeypatch, _candles([10.0] * 20 + [11.0]))
    del df["volume"]

    names = _pattern_names()
    assert "放量突破20日高点" not in names


@pytest.mark.parametrize("unverified", [True, pd.NA])
def test_unverified_volume_cannot_confirm_a_breakout(monkeypatch, unverified):
    df = _serve_history(monkeypatch, _candles([10.0] * 20 + [11.0]))
    df["volume"] = [100] * 20 + [200]
    df.attrs["volume_unverified"] = unverified

    result = analysis_tools._handle_analyze_pattern(STOCK_CODE)
    assert "放量突破20日高点" not in result.get("summary", "")


@pytest.mark.parametrize("today, expected", [(149, False), (150, False), (151, True)])
def test_breakout_volume_threshold_is_strict(monkeypatch, today, expected):
    df = _serve_history(monkeypatch, _candles([10.0] * 20 + [11.0]))
    # 前 5 日均量 100；更早的缺失量不参与比较。
    df["volume"] = [float("nan")] * 15 + [0, 80, 120, 130, 170, today]

    result = analysis_tools._handle_analyze_pattern(STOCK_CODE)
    breakouts = [p for p in result["patterns"] if p["type"] == "bullish_breakout"]
    assert [p["pattern"] for p in breakouts] == (["放量突破20日高点"] if expected else [])
