# -*- coding: utf-8 -*-
"""Issue #170：BaseFetcher 原始层对有限价格与真实零量的语义。

覆盖 harness replay_170 的四个 raw 需求：
- 前期均量非正时量比不可计算（NaN），不再产生 inf / 强填 1.0；
- 真实零量对正基线仍是量比 0；
- 成交量缺失的行保留（价格不丢），量比为缺失值；
- 收盘价无效（None / 0 / ±inf）的 K 线整行剔除。
"""

import pandas as pd
import pytest

from data_provider.base import BaseFetcher


class RecordedDailyFetcher(BaseFetcher):
    """与验收 harness 相同口径的最小取数器：直接回放已记录日线。"""

    name = "RecordedDailyFixture"

    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def _fetch_raw_data(self, stock_code: str, start_date: str, end_date: str) -> pd.DataFrame:
        return pd.DataFrame(self._rows)

    def _normalize_data(self, raw: pd.DataFrame, stock_code: str) -> pd.DataFrame:
        return raw.rename(columns={"trade_date": "date", "last": "close", "shares": "volume"})


def _replay_frame(closes, volumes) -> pd.DataFrame:
    dates = pd.bdate_range(end="2026-10-16", periods=36)
    rows = [
        {
            "trade_date": day,
            "last": close,
            "open": 9.5,
            "high": 10.5,
            "low": 9.0,
            "shares": vol,
            "amount": 0 if vol == 0 else (None if vol is None else 1000),
            "pct_chg": 0,
        }
        for day, close, vol in zip(dates, closes, volumes)
    ]
    fetcher = RecordedDailyFetcher(rows)
    return fetcher.get_daily_data("600519", dates[0].date().isoformat(), "2026-10-16")


def test_nonpositive_prior_average_yields_missing_ratio_not_inf():
    closes = [10] * 35 + [11]
    volumes = [10] * 30 + [0] * 5 + [100]
    frame = _replay_frame(closes, volumes)

    row = frame.set_index("date").iloc[-1]
    assert row["volume"] == 100
    assert pd.isna(row["volume_ratio"])


def test_valid_zero_volume_against_positive_baseline_keeps_zero_ratio():
    closes = [10] * 35 + [10]
    volumes = [10] * 30 + [0] * 4 + [100, 0]
    frame = _replay_frame(closes, volumes)

    row = frame.set_index("date").iloc[-1]
    assert row["volume"] == 0
    assert pd.notna(row["volume_ratio"])
    assert row["volume_ratio"] == 0


def test_missing_volume_row_keeps_price_and_missing_ratio():
    closes = [10] * 35 + [10]
    volumes = [10] * 35 + [None]
    frame = _replay_frame(closes, volumes)

    assert len(frame) == 36
    row = frame.set_index("date").iloc[-1]
    assert row["close"] == 10
    assert pd.isna(row["volume"])
    assert pd.isna(row["volume_ratio"])


def test_invalid_closes_are_removed_as_whole_candles():
    closes = [10] * 32 + [float("inf"), 0, float("-inf"), None]
    volumes = [11] * 36
    frame = _replay_frame(closes, volumes)

    remaining = set(frame["date"].dt.date)
    dropped = set(pd.bdate_range(end="2026-10-16", periods=4).date)
    assert remaining.isdisjoint(dropped)
    assert len(frame) == 32
    assert (frame["close"] > 0).all()


def test_first_bar_has_no_computable_ratio_and_never_publishes_1_0():
    closes = [10] * 36
    volumes = [10] * 36
    frame = _replay_frame(closes, volumes)

    # 首根日线无前期基线：量比不可计算，不发布伪造的 1.0（issue #170）。
    assert pd.isna(frame["volume_ratio"].iloc[0])


def test_partial_prior_baseline_never_yields_a_measured_ratio():
    closes = [10] * 36
    volumes = [10] * 30 + [0, None, 10, 10, 10, 100]
    frame = _replay_frame(closes, volumes)

    # 前 5 日窗口含缺失样本：量比不可计算，不得用 4 个样本伪造测量值。
    assert pd.isna(frame.set_index("date").iloc[-1]["volume_ratio"])


@pytest.mark.parametrize("bad_volume", [float("inf"), -50.0])
def test_raw_nonfinite_or_negative_volume_becomes_missing(bad_volume):
    closes = [10] * 36
    volumes = [10] * 35 + [bad_volume]
    frame = _replay_frame(closes, volumes)

    row = frame.set_index("date").iloc[-1]
    assert row["close"] == 10
    assert pd.isna(row["volume"])
    assert pd.isna(row["volume_ratio"])


@pytest.mark.parametrize("bad_date", [pd.NaT, "not-a-date"])
def test_unparsable_date_row_dropped_individually_keeps_siblings(bad_date):
    dates = pd.bdate_range(end="2026-10-16", periods=36)
    closes = [10.0] * 36
    volumes = [10.0] * 36
    rows = [
        {
            "trade_date": day,
            "last": close,
            "open": 9.5,
            "high": 10.5,
            "low": 9.0,
            "shares": vol,
            "amount": 1000.0,
            "pct_chg": 0,
        }
        for day, close, vol in zip(dates, closes, volumes)
    ]
    rows[-1]["trade_date"] = bad_date  # 异型行：日期无法解析

    fetcher = RecordedDailyFetcher(rows)
    frame = fetcher.get_daily_data("600519", dates[0].date().isoformat(), "2026-10-16")

    assert len(frame) == 35
    assert frame["date"].notna().all()
    assert frame["close"].iloc[-1] == 10.0  # 兄弟行完整保留


def test_nonfinite_amount_becomes_missing_but_row_survives():
    dates = pd.bdate_range(end="2026-10-16", periods=36)
    rows = [
        {
            "trade_date": day,
            "last": 10.0,
            "open": 9.5,
            "high": 10.5,
            "low": 9.0,
            "shares": 10.0,
            "amount": float("inf"),
            "pct_chg": 0,
        }
        for day in dates
    ]
    fetcher = RecordedDailyFetcher(rows)
    frame = fetcher.get_daily_data("600519", dates[0].date().isoformat(), "2026-10-16")

    assert len(frame) == 36
    assert pd.isna(frame["amount"]).all()
    assert (frame["volume"] == 10.0).all()
