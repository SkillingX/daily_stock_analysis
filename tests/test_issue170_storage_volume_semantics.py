# -*- coding: utf-8 -*-
"""Issue #170：日线存储层对零量、缺失量与遗留非有限量比的语义。

覆盖 harness replay_170 的两个存储需求：
- 新写入行保留真实零量（0.0）、缺失量（NULL），不可计算的量比落 NULL；
- 遗留行中已持久化的 inf 量比读取时视为不可用（None），不改写历史数据。
"""

import sqlite3
from datetime import date

import pandas as pd
import pytest

from src.storage import DatabaseManager


@pytest.fixture()
def db(tmp_path, monkeypatch):
    DatabaseManager.reset_instance()
    manager = DatabaseManager(db_url=f"sqlite:///{tmp_path / 'issue170.db'}")
    monkeypatch.setattr("src.storage.get_db", lambda: manager)
    yield manager
    DatabaseManager.reset_instance()


def _daily_frame(volumes, ratios) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "code": "600519",
            "date": [date(2026, 10, 8 + offset) for offset in range(len(volumes))],
            "open": [10.0] * len(volumes),
            "high": [10.5] * len(volumes),
            "low": [9.5] * len(volumes),
            "close": [10.0] * len(volumes),
            "volume": volumes,
            "amount": [1000.0] * len(volumes),
            "pct_chg": [0.0] * len(volumes),
            "volume_ratio": ratios,
            "data_source": "RecordedDailyFixture",
        }
    )


def _raw_rows(manager: DatabaseManager):
    db_file = str(manager._db_url).replace("sqlite:///", "")
    connection = sqlite3.connect(db_file)
    try:
        return connection.execute(
            "SELECT volume, volume_ratio FROM stock_daily ORDER BY date"
        ).fetchall()
    finally:
        connection.close()


def test_new_rows_preserve_zero_volume_null_volume_and_null_ratio(db):
    frame = _daily_frame(
        volumes=[100.0, 0.0, None],
        ratios=[float("nan"), 0.0, float("nan")],
    )
    db.save_daily_data(frame, "600519", "RecordedDailyFixture")

    assert _raw_rows(db) == [(100.0, None), (0.0, 0.0), (None, None)]


def test_legacy_inf_volume_ratio_reads_back_unavailable(db):
    frame = _daily_frame(volumes=[100.0], ratios=[1.5])
    db.save_daily_data(frame, "600519", "RecordedDailyFixture")
    # 模拟规范化实施前的历史行：inf 量比已持久化。
    with db._engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE stock_daily SET volume_ratio = 9e999 WHERE date = '2026-10-08'"
        )

    bars = db.get_data_range("600519", date(2026, 10, 8), date(2026, 10, 8))
    assert len(bars) == 1
    assert bars[0].to_dict()["volume_ratio"] is None


def test_get_analysis_context_reads_legacy_inf_ratio_as_none(db):
    frame = _daily_frame(volumes=[100.0, 100.0], ratios=[float("inf"), 2.0])
    db.save_daily_data(frame, "600519", "RecordedDailyFixture")

    context = db.get_analysis_context("600519")
    assert context is not None
    assert context["today"]["volume_ratio"] == 2.0
    assert context["yesterday"]["volume_ratio"] is None


def test_save_persists_nonfinite_fields_as_null(db):
    frame = _daily_frame(volumes=[float("inf"), 50.0], ratios=[1.0, 2.0])
    frame.loc[0, "amount"] = float("-inf")

    db.save_daily_data(frame, "600519", "RecordedDailyFixture")

    assert _raw_rows(db) == [(None, 1.0), (50.0, 2.0)]


def test_to_dict_sanitizes_legacy_nonfinite_optional_fields(db):
    frame = _daily_frame(volumes=[100.0], ratios=[1.5])
    db.save_daily_data(frame, "600519", "RecordedDailyFixture")
    with db._engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE stock_daily SET volume = 9e999, amount = 9e999 WHERE date = '2026-10-08'"
        )

    bars = db.get_data_range("600519", date(2026, 10, 8), date(2026, 10, 8))
    payload = bars[0].to_dict()
    assert payload["volume"] is None
    assert payload["amount"] is None
    assert payload["close"] == 10.0


def test_analysis_context_volume_change_ratio_distinguishes_zero_and_unavailable(db):
    # 今日真零量对正基线 → 比值 0；今日量不可核实 → 比值缺失。
    frame = _daily_frame(volumes=[100.0, 0.0], ratios=[1.0, None])
    db.save_daily_data(frame, "600519", "RecordedDailyFixture")

    context = db.get_analysis_context("600519")
    assert context is not None
    assert context["volume_change_ratio"] == 0.0

    with db._engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE stock_daily SET volume = 9e999 WHERE date = '2026-10-09'"
        )
    context = db.get_analysis_context("600519")
    assert context is not None
    assert "volume_change_ratio" not in context


def test_analysis_context_inf_prior_volume_does_not_fake_zero_ratio(db):
    frame = _daily_frame(volumes=[100.0, 100.0], ratios=[1.0, 1.0])
    db.save_daily_data(frame, "600519", "RecordedDailyFixture")
    with db._engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE stock_daily SET volume = 9e999 WHERE date = '2026-10-08'"
        )

    context = db.get_analysis_context("600519")
    assert context is not None
    assert "volume_change_ratio" not in context


def test_analysis_context_price_change_ratio_rejects_nonfinite_close(db):
    frame = _daily_frame(volumes=[100.0, 100.0], ratios=[1.0, 1.0])
    frame.loc[1, "close"] = 11.0
    db.save_daily_data(frame, "600519", "RecordedDailyFixture")

    context = db.get_analysis_context("600519")
    assert context is not None
    assert context["price_change_ratio"] == pytest.approx(10.0)

    with db._engine.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE stock_daily SET close = 9e999 WHERE date = '2026-10-09'"
        )
    context = db.get_analysis_context("600519")
    assert context is not None
    assert "price_change_ratio" not in context


def test_analysis_context_zero_close_yields_no_fake_minus_100_percent(db):
    # close=0 不是合法报价：不得产出 -100% 伪涨跌幅（issue #170）。
    frame = _daily_frame(volumes=[100.0, 100.0], ratios=[1.0, 1.0])
    frame.loc[1, "close"] = 0.0
    db.save_daily_data(frame, "600519", "RecordedDailyFixture")

    context = db.get_analysis_context("600519")
    assert context is not None
    assert "price_change_ratio" not in context
