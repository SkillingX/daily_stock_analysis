# -*- coding: utf-8 -*-
"""STAR Market CDRs (689xxx) trade with the same ±20% price limit as 688xxx shares."""

from unittest.mock import patch

import pandas as pd
import pytest

from data_provider.akshare_fetcher import AkshareFetcher
from data_provider.base import is_kc_cy_stock
from data_provider.tickflow_fetcher import TickFlowFetcher


@pytest.mark.parametrize(
    "code",
    ["688981", "689009", "689009.SH", "300750", "301012"],
)
def test_star_and_chinext_codes_have_20pct_limit(code):
    assert is_kc_cy_stock(code)


@pytest.mark.parametrize(
    "code",
    ["600519", "605499", "601888", "000001", "002594", "003816", ""],
)
def test_main_board_codes_are_not_star_or_chinext(code):
    assert not is_kc_cy_stock(code)


def test_tickflow_limit_ratio_for_star_cdr():
    assert TickFlowFetcher._get_limit_ratio("689009", "九号公司") == 0.20
    assert TickFlowFetcher._get_limit_ratio("688981", "中芯国际") == 0.20
    assert TickFlowFetcher._get_limit_ratio("600519", "贵州茅台") == 0.10


@pytest.mark.parametrize(
    ("close", "expect_up", "expect_down"),
    [
        (60.0, 1, 0),  # +20% -> limit-up
        (55.0, 0, 0),  # +10% -> not a STAR limit
        (40.0, 0, 1),  # -20% -> limit-down
        (45.0, 0, 0),  # -10% -> not a STAR limit
    ],
    ids=["plus20", "plus10", "minus20", "minus10"],
)
def test_get_market_stats_applies_board_limit_bands(close, expect_up, expect_down):
    """公共入口：689009 各涨跌幅独立成次调用，东财原始载荷下按科创板 ±20% 分类。

    688 与主板对照行固定为涨停基线 2；若实现错误按主板 ±10% 截断，
    +10/-10 用例会改变计数（55.0/45.0 成为 ±10% 档涨/跌停），无法靠换行掩盖。
    """
    fetcher = AkshareFetcher(sleep_min=0, sleep_max=0)
    payload = pd.DataFrame(
        [
            # 代码, 名称, 最新价, 昨收, 成交额
            ["689009", "九号公司", close, 50.0, 100_000_000.0],
            ["688981", "中芯国际", 60.0, 50.0, 100_000_000.0],  # 固定 +20% 科创板对照
            ["600000", "浦发银行", 11.0, 10.0, 100_000_000.0],  # 固定 +10% 主板对照
        ],
        columns=["代码", "名称", "最新价", "昨收", "成交额"],
    )

    with patch("akshare.stock_zh_a_spot_em", return_value=payload):
        stats = fetcher.get_market_stats()

    assert stats is not None
    assert stats["limit_up_count"] == expect_up + 2
    assert stats["limit_down_count"] == expect_down
