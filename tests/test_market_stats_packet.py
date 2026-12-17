# -*- coding: utf-8 -*-
"""A-share market-stats packet contract at each provider's public boundary.

issue #171 契约：每个 A 股数据源的 ``get_market_stats()`` 公共入口

- 返回 ``None``：整包不可用（全无效但非空响应、无有效行），调用方继续
  现有有界兜底；
- 返回 ``dict``：逐字段可用，缺失字段为 ``None``，真实零原样保留；
- ``observed_trade_date`` / ``observed_at`` 仅在原始源实际提供交易日期或
  观测时点时非 ``None``，未提供时保持未知，不得回填宿主报告时间。
"""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from data_provider.akshare_fetcher import AkshareFetcher
from data_provider.efinance_fetcher import EfinanceFetcher
from data_provider.tickflow_fetcher import TickFlowFetcher
from data_provider.tushare_fetcher import TushareFetcher


_TRADE_DATE = "2026-12-17"
_UPDATED_AT = "2026-12-17T15:00:00+08:00"


def _ef_breadth_frame(rows, with_dates=True):
    if with_dates:
        rows = [list(row) + [_TRADE_DATE, _UPDATED_AT] for row in rows]
        columns = ["股票代码", "股票名称", "最新价", "昨收", "成交额", "交易日期", "更新时间"]
    else:
        columns = ["股票代码", "股票名称", "最新价", "昨收", "成交额"]
    return pd.DataFrame(rows, columns=columns)


_FULL_ROW = ["600519", "贵州茅台", 10.4, 10.0, 1_400_000_000.0]
_DOWN_ROW = ["600036", "招商银行", 9.9, 10.0, 520_000_000.0]
_FLAT_ROW = ["689009", "九号公司-WD", 10.0, 10.0, 180_000_000.0]


@pytest.fixture()
def efinance_fetcher():
    fetcher = EfinanceFetcher(sleep_min=0, sleep_max=0)
    with patch("data_provider.efinance_fetcher._realtime_cache", {"data": None, "timestamp": 0.0, "ttl": 60}):
        yield fetcher


def test_all_dash_quote_rows_yield_no_packet(efinance_fetcher):
    """停牌占位行（价格字段全 ``-``）不构成可用统计包。"""
    frame = _ef_breadth_frame([["600519", "贵州茅台", "-", "-", None]], with_dates=False)

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is None


def test_missing_amount_keeps_counts_and_real_zero_limits(efinance_fetcher):
    """价格有效而成交额缺失：家数与涨跌停真实零保留，成交额披露缺失。"""
    frame = _ef_breadth_frame(
        [
            ["600519", "贵州茅台", 10.4, 10.0, None],
            ["600036", "招商银行", 9.9, 10.0, None],
            ["689009", "九号公司-WD", 10.0, 10.0, None],
        ],
        with_dates=False,
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet == {
        "up_count": 1,
        "down_count": 1,
        "flat_count": 1,
        "limit_up_count": 0,
        "limit_down_count": 0,
        "total_amount": None,
        "observed_trade_date": None,
        "observed_at": None,
    }


def test_full_packet_carries_real_zero_limits_and_source_observation(efinance_fetcher):
    """完整有效行情：成交额合计为真实值，未触及涨跌停计真实零，观测字段来自原始列。"""
    frame = _ef_breadth_frame(
        [
            _FULL_ROW,
            _DOWN_ROW,
            _FLAT_ROW,
        ],
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet == {
        "up_count": 1,
        "down_count": 1,
        "flat_count": 1,
        "limit_up_count": 0,
        "limit_down_count": 0,
        "total_amount": 21.0,
        "observed_trade_date": "2026-12-17",
        "observed_at": "2026-12-17T15:00:00+08:00",
    }


def test_absent_date_columns_keep_observation_unknown(efinance_fetcher):
    """真实 efinance 响应没有日期列：观测时点保持未知而不是宿主时间。"""
    frame = _ef_breadth_frame([_FULL_ROW, _DOWN_ROW, _FLAT_ROW], with_dates=False)

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["total_amount"] == 21.0
    assert packet["observed_trade_date"] is None
    assert packet["observed_at"] is None


def test_positive_infinite_amount_is_not_qualified(efinance_fetcher):
    """+inf 成交额不合格：合计只用有限正值，不泄漏 inf 也不算可核实观测。"""
    frame = _ef_breadth_frame(
        [
            _FULL_ROW,
            _DOWN_ROW,
            ["689009", "九号公司-WD", 10.0, 10.0, float("inf")],
        ],
        with_dates=False,
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["total_amount"] == 19.2


def test_absent_price_columns_keep_qualified_amount(efinance_fetcher):
    """价格列完全缺失而成交额有效：保留 amount-only 部分包，不整包丢弃。"""
    frame = pd.DataFrame(
        [
            ["600519", 1_400_000_000.0],
            ["600036", 520_000_000.0],
        ],
        columns=["股票代码", "成交额"],
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["up_count"] is None
    assert packet["total_amount"] == 19.2


def test_na_name_does_not_raise(efinance_fetcher):
    """名称为 pd.NA 的价格行不得抛错，按非 ST 计数。"""
    frame = _ef_breadth_frame(
        [
            _FULL_ROW,
            _DOWN_ROW,
            ["689009", pd.NA, 10.0, 10.0, 180_000_000.0],
        ],
        with_dates=False,
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["flat_count"] == 1
    assert packet["total_amount"] == 21.0


def test_observation_comes_from_contributing_rows_only(efinance_fetcher):
    """无效首行的日期不得归因；观测取自真正贡献家数的行。"""
    frame = pd.DataFrame(
        [
            ["600001", "无效行", "-", "-", None, "2026-12-01", "2026-12-01T09:30:00"],
            ["600519", "贵州茅台", 10.4, 10.0, 1_400_000_000.0, "2026-12-17", "2026-12-17T15:00:00"],
        ],
        columns=["股票代码", "股票名称", "最新价", "昨收", "成交额", "交易日期", "更新时间"],
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["observed_trade_date"] == "2026-12-17"
    assert packet["observed_at"] == "2026-12-17T15:00:00"


@pytest.mark.parametrize(
    "rows",
    [
        # 当前日 + 前一日（陈旧行在前）
        [
            ["600519", "贵州茅台", 10.4, 10.0, 1_400_000_000.0, "2026-12-16", "2026-12-16T15:00:00"],
            ["600036", "招商银行", 9.9, 10.0, 520_000_000.0, "2026-12-17", "2026-12-17T15:00:00"],
        ],
        # 反序：前一日 + 当前日
        [
            ["600036", "招商银行", 9.9, 10.0, 520_000_000.0, "2026-12-17", "2026-12-17T15:00:00"],
            ["600519", "贵州茅台", 10.4, 10.0, 1_400_000_000.0, "2026-12-16", "2026-12-16T15:00:00"],
        ],
    ],
    ids=["stale-first", "current-first"],
)
def test_conflicting_contributing_dates_reject_whole_packet(
    efinance_fetcher, rows
):
    """两个贡献行日期互相矛盾：不是单日统计包，整包放弃（None）。

    混合计数曾以「未知观测日」冒充当日宽度（82/强告警反例，issue #171
    复审）；已知矛盾的包交还既有 manager 尝试下一数据源。
    """
    frame = pd.DataFrame(
        rows,
        columns=["股票代码", "股票名称", "最新价", "昨收", "成交额", "交易日期", "更新时间"],
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is None


def test_malformed_date_and_timestamp_text_rejected(efinance_fetcher):
    """「20267699」不是日期、「not a timestamp」不是时点：格式不可核实即未知。"""
    frame = _ef_breadth_frame([_FULL_ROW, _DOWN_ROW, _FLAT_ROW])
    frame["交易日期"] = "20267699"
    frame["更新时间"] = "not a timestamp"

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["observed_trade_date"] is None
    assert packet["observed_at"] is None


def test_null_explicit_date_row_falls_back_to_aware_timestamp(efinance_fetcher):
    """显式日期列整列存在但个别行单元格为 NULL：该行回退到自身 aware 派生日。

    复审反例：NULL 日期+昨日 aware 时间戳的行不能躲过冲突检测——否则
    NULL+12-16 与显式+12-17 的混合包继续冒充当日宽度（82/强告警）。
    naive 宿主展示时刻仍不作日期证据。
    """
    frame = pd.DataFrame(
        [
            # NULL 显式日期 + aware 12-16 时间戳 → 行证据 12-16
            ["600519", "贵州茅台", 10.4, 10.0, 1_400_000_000.0, None, "2026-12-16T15:00:00+08:00"],
            # 显式 12-17 + aware 12-17 → 行证据 12-17
            ["600036", "招商银行", 9.9, 10.0, 520_000_000.0, "2026-12-17", "2026-12-17T15:00:00+08:00"],
        ],
        columns=["股票代码", "股票名称", "最新价", "昨收", "成交额", "交易日期", "更新时间"],
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is None  # 跨日矛盾：整包放弃，manager 尝试下一源


def test_naive_timestamp_with_null_explicit_date_stays_unknown(efinance_fetcher):
    """NULL 显式日期 + naive 宿主展示时刻：内嵌日历日不作证据，观测未知。"""
    frame = pd.DataFrame(
        [
            ["600519", "贵州茅台", 10.4, 10.0, 1_400_000_000.0, None, "2026-12-17 15:00:00"],
            ["600036", "招商银行", 9.9, 10.0, 520_000_000.0, "2026-12-17", "2026-12-17 15:00:00"],
        ],
        columns=["股票代码", "股票名称", "最新价", "昨收", "成交额", "交易日期", "更新时间"],
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["observed_trade_date"] == "2026-12-17"  # 来自显式列
    # naive 宿主串仍作时点证据透传（既有契约），但不作日期证据。
    assert packet["observed_at"] == "2026-12-17 15:00:00"


def test_native_efinance_time_columns_are_used(efinance_fetcher):
    """efinance 原生列：最新交易日为 ISO 日、更新时间为宿主本地串原样透传。"""
    frame = _ef_breadth_frame([_FULL_ROW, _DOWN_ROW, _FLAT_ROW])
    frame = frame.rename(columns={"交易日期": "最新交易日", "更新时间": "更新时间"})
    frame["更新时间"] = "2026-12-17 15:00:03"  # datetime.fromtimestamp 的 naive 形状

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["observed_trade_date"] == "2026-12-17"
    assert packet["observed_at"] == "2026-12-17 15:00:03"


def test_time_only_timestamp_retained_without_inventing_date(efinance_fetcher):
    """只有时刻没有日期：保留时刻本身，不发明日期。"""
    frame = _ef_breadth_frame([_FULL_ROW, _DOWN_ROW, _FLAT_ROW], with_dates=False)
    frame["时间戳"] = "15:00:00"

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["observed_at"] == "15:00:00"
    assert packet["observed_trade_date"] is None


def test_priced_rows_without_amount_keep_observation(efinance_fetcher):
    """真实 efinance 响应：价格可用而成交额缺失的家数行同样贡献观测证据。"""
    frame = pd.DataFrame(
        [
            ["600001", "无效行", "-", "-", None, "2026-12-01", "2026-12-01 09:30:00"],
            ["600519", "贵州茅台", 10.4, 10.0, None, "2026-12-17", "2026-12-17 15:00:03"],
            ["600036", "招商银行", 9.9, 10.0, None, "2026-12-17", "2026-12-17 15:00:03"],
        ],
        columns=["股票代码", "股票名称", "最新价", "昨收", "成交额", "最新交易日", "更新时间"],
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["up_count"] == 1
    assert packet["down_count"] == 1
    assert packet["total_amount"] is None
    # 观测来自真正贡献家数的行：无效首行的日期不得归因。
    assert packet["observed_trade_date"] == "2026-12-17"
    assert packet["observed_at"] == "2026-12-17 15:00:03"


def test_impossible_datetime_values_rejected(efinance_fetcher):
    """格式形似但数值不可能的日期/时间（2026-99-99T29:99:99）保持未知。"""
    frame = _ef_breadth_frame([_FULL_ROW, _DOWN_ROW, _FLAT_ROW])
    frame["交易日期"] = "2026-12-17"
    frame["更新时间"] = "2026-99-99T29:99:99+08:00"

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["observed_trade_date"] == "2026-12-17"
    assert packet["observed_at"] is None


def test_time_only_row_then_dated_row_combine_coherent_evidence(efinance_fetcher):
    """time-only 首贡献行后接同刻且带已验证日期的行：日期证据不被首行隐藏。"""
    frame = pd.DataFrame(
        [
            ["600001", "金额行", "-", "-", 1_000_000.0, None, "15:00:00"],
            ["600519", "贵州茅台", 10.4, 10.0, 1_400_000_000.0, "2026-12-17", "15:00:00"],
        ],
        columns=["股票代码", "股票名称", "最新价", "昨收", "成交额", "交易日期", "时间戳"],
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["up_count"] == 1
    assert packet["observed_at"] == "15:00:00"
    assert packet["observed_trade_date"] == "2026-12-17"


def test_price_qualified_flat_row_with_zero_amount_is_not_a_breadth_row(efinance_fetcher):
    """真实零成交（停牌）行计入成交额合计口径之外，也不得充当平盘家数。"""
    frame = _ef_breadth_frame(
        [
            _FULL_ROW,
            _DOWN_ROW,
            ["600001", "停牌示例", 10.0, 10.0, 0.0],
        ],
        with_dates=False,
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["flat_count"] == 0
    assert packet["total_amount"] == 19.2


# ---------------------------------------------------------------------------
# AkShare：东财全无效继续现有新浪兜底；部分有效包不换端点重取。
# ---------------------------------------------------------------------------

def _ak_frame(rows):
    return pd.DataFrame(rows, columns=["代码", "名称", "最新价", "昨收", "成交额"])


_AK_FULL = ["600519", "贵州茅台", 10.4, 10.0, 1_400_000_000.0]
_AK_DOWN = ["600036", "招商银行", 9.9, 10.0, 520_000_000.0]
_AK_FLAT = ["689009", "九号公司-WD", 10.0, 10.0, 180_000_000.0]


def test_akshare_all_invalid_eastmoney_rows_continue_to_sina():
    """东财响应全为无效行（整包不可用）时，继续既有的新浪兜底。"""
    fetcher = AkshareFetcher(sleep_min=0, sleep_max=0)
    invalid = _ak_frame([["600519", "贵州茅台", "-", "-", 0]])
    valid = _ak_frame([_AK_FULL, _AK_DOWN, _AK_FLAT])

    with patch("akshare.stock_zh_a_spot_em", return_value=invalid), patch(
        "akshare.stock_zh_a_spot", return_value=valid
    ) as sina:
        packet = fetcher.get_market_stats()

    assert sina.call_count == 1
    assert packet == {
        "up_count": 1,
        "down_count": 1,
        "flat_count": 1,
        "limit_up_count": 0,
        "limit_down_count": 0,
        "total_amount": 21.0,
        "observed_trade_date": None,
        "observed_at": None,
    }


def test_akshare_partial_eastmoney_packet_is_returned_without_requery():
    """东财只返回可核实的成交额时保持部分包，不混拼新浪的另一套统计。"""
    fetcher = AkshareFetcher(sleep_min=0, sleep_max=0)
    partial = _ak_frame([["600519", "贵州茅台", 0, -1, 1_200_000_000.0]])

    with patch("akshare.stock_zh_a_spot_em", return_value=partial), patch(
        "akshare.stock_zh_a_spot"
    ) as sina:
        packet = fetcher.get_market_stats()

    sina.assert_not_called()
    assert packet == {
        "up_count": None,
        "down_count": None,
        "flat_count": None,
        "limit_up_count": None,
        "limit_down_count": None,
        "total_amount": 12.0,
        "observed_trade_date": None,
        "observed_at": None,
    }


# ---------------------------------------------------------------------------
# Tushare：daily 快照携带源端交易日，rt_k 全无效不产出假包。
# ---------------------------------------------------------------------------

def _make_tushare_fetcher() -> TushareFetcher:
    with patch.object(TushareFetcher, "_init_api", return_value=None):
        fetcher = TushareFetcher()
    fetcher._api = object()
    return fetcher


def test_tushare_daily_snapshot_reports_source_trade_date():
    """Tushare 日线快照观测日来自源端 trade_date 列（可能是前一交易日）。"""
    fetcher = _make_tushare_fetcher()
    daily = pd.DataFrame(
        [
            ["600519.SH", "20261216", 10.4, 10.0, 1_400_000.0, "贵州茅台"],
            ["600036.SH", "20261216", 9.9, 10.0, 520_000.0, "招商银行"],
            ["689009.SH", "20261216", 10.0, 10.0, 180_000.0, "九号公司-WD"],
        ],
        columns=["ts_code", "trade_date", "close", "pre_close", "amount", "name"],
    )
    basic = pd.DataFrame([["600519.SH", "贵州茅台"]], columns=["ts_code", "name"])

    def fake_call(name, **kwargs):
        assert name in ("daily", "stock_basic")
        return daily if name == "daily" else basic

    with patch.object(fetcher, "_get_china_now", return_value=datetime(2026, 12, 17, 20, 0)), patch.object(
        fetcher, "_get_trade_dates", return_value=["20261217", "20261216"]
    ), patch.object(fetcher, "_pick_trade_date", return_value="20261216"), patch.object(
        fetcher, "_call_api_with_rate_limit", side_effect=fake_call
    ) as call:
        packet = fetcher.get_market_stats()

    called_names = [c.args[0] for c in call.call_args_list]
    assert "rt_k" not in called_names
    assert packet is not None
    assert packet["total_amount"] == pytest.approx((1_400_000.0 + 520_000.0 + 180_000.0) * 1000 / 1e8)
    assert packet["observed_trade_date"] == "2026-12-16"


def test_tushare_rt_k_all_invalid_rows_yield_no_packet():
    """rt_k 行情全部无效时不产出全零假包，交给调用方继续兜底。"""
    fetcher = _make_tushare_fetcher()
    invalid = pd.DataFrame(
        [["600519.SH", "-", "10.0", None], ["600036.SH", 0, "-1", None]],
        columns=["ts_code", "close", "pre_close", "amount"],
    )

    with patch.object(fetcher, "_get_china_now", return_value=datetime(2026, 12, 17, 14, 0)), patch.object(
        fetcher, "_get_trade_dates", return_value=["20261217"]
    ), patch.object(fetcher, "_call_api_with_rate_limit", return_value=invalid):
        packet = fetcher.get_market_stats()

    assert packet is None


def test_tushare_rt_k_requests_consumed_fields_plus_trade_time():
    """rt_k 单次请求只带已消费字段加官方可选 trade_time；时刻证据保留、日期不发明。"""
    fetcher = _make_tushare_fetcher()
    valid = pd.DataFrame(
        [
            ["600519.SH", 10.4, 10.0, 1_400_000.0, "15:00:00", "贵州茅台"],
            ["600036.SH", 9.9, 10.0, 520_000.0, "15:00:01", "招商银行"],
            ["600001.SH", 5.25, 5.0, 100_000.0, "15:00:02", "ST 样例"],
        ],
        columns=["ts_code", "close", "pre_close", "amount", "trade_time", "name"],
    )

    with patch.object(fetcher, "_get_china_now", return_value=datetime(2026, 12, 17, 14, 0)), patch.object(
        fetcher, "_get_trade_dates", return_value=["20261217"]
    ), patch.object(fetcher, "_call_api_with_rate_limit", return_value=valid) as call:
        packet = fetcher.get_market_stats()

    assert call.call_count == 1
    kwargs = call.call_args.kwargs
    assert kwargs["ts_code"] == "3*.SZ,6*.SH,0*.SZ,92*.BJ"
    assert set(str(kwargs["fields"]).split(",")) == {"ts_code", "name", "close", "pre_close", "amount", "trade_time"}
    assert packet is not None
    assert packet["up_count"] == 2
    assert packet["down_count"] == 1
    # native name 列保持 5% ST 涨跌停资格（5.25 = 5.0 × 1.05）。
    assert packet["limit_up_count"] == 1
    assert packet["observed_at"] == "15:00:00"
    # time-only 永不暗示日期。
    assert packet["observed_trade_date"] is None


def test_yuan_scale_overflow_yields_unknown_amount(efinance_fetcher):
    """超大有限元先缩放再累加：两个 1e308 元合计为有限 2e300 亿而非 inf。"""
    frame = pd.DataFrame(
        [
            ["600519", "贵州茅台", 10.4, 10.0, 1e308],
            ["600036", "招商银行", 9.9, 10.0, 1e308],
        ],
        columns=["股票代码", "股票名称", "最新价", "昨收", "成交额"],
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["up_count"] == 1
    assert packet["down_count"] == 1
    assert packet["total_amount"] == pytest.approx(2e300, rel=1e-9)


def test_invalid_offset_rejected(efinance_fetcher):
    """+99:99 这类非法时区偏移使整串时点不合格：不得预先剥离再验证。"""
    frame = _ef_breadth_frame([_FULL_ROW, _DOWN_ROW, _FLAT_ROW])
    frame["更新时间"] = "2026-12-17T15:00:00+99:99"

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["observed_trade_date"] == "2026-12-17"
    assert packet["observed_at"] is None


def test_aware_timestamp_contradicting_explicit_date_drops_time_only(efinance_fetcher):
    """aware 时间戳（上海日）与同行显式交易日矛盾：弃时间戳、保留显式日期。"""
    frame = pd.DataFrame(
        [
            ["600519", "贵州茅台", 10.4, 10.0, 1_400_000_000.0, "2026-12-17", "2026-12-16T15:00:00+08:00"],
            ["600036", "招商银行", 9.9, 10.0, 520_000_000.0, "2026-12-17", "2026-12-17 15:00:03"],
        ],
        columns=["股票代码", "股票名称", "最新价", "昨收", "成交额", "交易日期", "更新时间"],
    )

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["observed_trade_date"] == "2026-12-17"
    assert packet["observed_at"] == "2026-12-17 15:00:03"


def test_aware_timestamp_matching_explicit_date_is_retained(efinance_fetcher):
    """aware 时间戳上海日与显式交易日一致时照常保留。"""
    frame = _ef_breadth_frame([_FULL_ROW, _DOWN_ROW, _FLAT_ROW])
    frame["更新时间"] = "2026-12-17T15:00:00+08:00"

    with patch(
        "data_provider.efinance_fetcher._ef_call_with_timeout",
        side_effect=lambda fn, *a, **k: frame,
    ):
        packet = efinance_fetcher.get_market_stats()

    assert packet is not None
    assert packet["observed_trade_date"] == "2026-12-17"
    assert packet["observed_at"] == "2026-12-17T15:00:00+08:00"


def test_cross_row_rt_k_time_conflict_rejects_whole_packet():
    """两行 rt_k 全日期 trade_time 跨日冲突：混合包不是单日统计包，整包放弃。

    旧契约保留统计+双未知观测，会把陈旧/当日混合计数冒充当日宽度（issue
    #171 复审）；已知矛盾的包交还 manager 尝试下一数据源。
    """
    fetcher = _make_tushare_fetcher()
    valid = pd.DataFrame(
        [
            ["600519.SH", 10.4, 10.0, 1_400_000_000.0, "2026-12-16 15:00:00", "贵州茅台"],
            ["600036.SH", 9.9, 10.0, 520_000_000.0, "2026-12-17 15:00:01", "招商银行"],
        ],
        columns=["ts_code", "close", "pre_close", "amount", "trade_time", "name"],
    )

    with patch.object(fetcher, "_get_china_now", return_value=datetime(2026, 12, 17, 14, 0)), patch.object(
        fetcher, "_get_trade_dates", return_value=["20261217"]
    ), patch.object(fetcher, "_call_api_with_rate_limit", return_value=valid):
        packet = fetcher.get_market_stats()

    assert packet is None


def test_tushare_trade_time_with_full_date_supplies_date():
    """rt_k 的 trade_time 带可验证完整日期时可供应观测日。"""
    fetcher = _make_tushare_fetcher()
    valid = pd.DataFrame(
        [
            ["600519.SH", 10.4, 10.0, 1_400_000.0, "2026-12-17 15:00:00", "贵州茅台"],
            ["600036.SH", 9.9, 10.0, 520_000.0, "2026-12-17 15:00:01", "招商银行"],
        ],
        columns=["ts_code", "close", "pre_close", "amount", "trade_time", "name"],
    )

    with patch.object(fetcher, "_get_china_now", return_value=datetime(2026, 12, 17, 14, 0)), patch.object(
        fetcher, "_get_trade_dates", return_value=["20261217"]
    ), patch.object(fetcher, "_call_api_with_rate_limit", return_value=valid):
        packet = fetcher.get_market_stats()

    assert packet is not None
    assert packet["observed_at"] == "2026-12-17 15:00:00"
    assert packet["observed_trade_date"] == "2026-12-17"


# ---------------------------------------------------------------------------
# TickFlow：quote 字典流与 DataFrame 源共享同一份逐字段契约。
# ---------------------------------------------------------------------------

def _tick_quote(**overrides):
    # TickFlow SDK 0.1.25 的 Quote.timestamp 是 epoch 毫秒（无 trade_date 字段）。
    quote = {
        "symbol": "600519.SH",
        "last_price": 10.4,
        "prev_close": 10.0,
        "amount": 1_400_000_000.0,
        "timestamp": 1797490800000,  # 2026-12-17T15:00:00+08:00
    }
    quote.update(overrides)
    return quote


class _TickFlowStubQuotes:
    def __init__(self, quotes):
        self._quotes = quotes
        self.calls = []

    def get(self, *, universes):
        self.calls.append(list(universes))
        return list(self._quotes)


class _TickFlowStubClient:
    def __init__(self, quotes):
        self.quotes = _TickFlowStubQuotes(quotes)


def _tick_fetcher(quotes) -> TickFlowFetcher:
    fetcher = TickFlowFetcher(api_key="sk-test")
    fetcher._client = _TickFlowStubClient(quotes)
    return fetcher


def test_tickflow_all_invalid_quotes_yield_no_packet():
    """最新价 0/-、昨收 -1/0、成交额 null/- 的响应整包不可用。"""
    fetcher = _tick_fetcher(
        [
            _tick_quote(last_price=0, prev_close=-1, amount=None, symbol="600519.SH"),
            _tick_quote(last_price="-", prev_close=0, amount="-", symbol="600036.SH"),
        ]
    )

    assert fetcher.get_market_stats() is None


def test_tickflow_invalid_price_with_valid_amount_keeps_amount_only_packet():
    """价格 0/-1 不产生虚假涨跌；可核实的 12 亿与其时钟保持为部分统计。"""
    fetcher = _tick_fetcher(
        [_tick_quote(last_price=0, prev_close=-1, amount=1_200_000_000.0)]
    )

    packet = fetcher.get_market_stats()

    assert packet == {
        "up_count": None,
        "down_count": None,
        "flat_count": None,
        "limit_up_count": None,
        "limit_down_count": None,
        "total_amount": 12.0,
        "observed_trade_date": "2026-12-17",
        "observed_at": "2026-12-17T15:00:00+08:00",
    }


def test_tickflow_sdk_epoch_millisecond_timestamp_derives_local_observation():
    """真实 SDK 形状（epoch 毫秒 int）派生本地时点与日期。"""
    fetcher = _tick_fetcher(
        [_tick_quote(symbol="600036.SH", last_price=9.9, prev_close=10.0, amount=520_000_000.0)]
    )

    packet = fetcher.get_market_stats()

    assert packet is not None
    assert packet["observed_at"] == "2026-12-17T15:00:00+08:00"
    assert packet["observed_trade_date"] == "2026-12-17"
    assert packet["down_count"] == 1


def test_tickflow_amount_only_row_with_clock_keeps_observation():
    """amount-only 包的时钟是其保留金额的源证据：观测字段不得丢失。"""
    fetcher = _tick_fetcher(
        [_tick_quote(last_price=0, prev_close=-1, amount=1_200_000_000.0)]
    )

    packet = fetcher.get_market_stats()

    assert packet is not None
    assert packet["total_amount"] == 12.0
    assert packet["observed_at"] == "2026-12-17T15:00:00+08:00"
    assert packet["observed_trade_date"] == "2026-12-17"


@pytest.mark.parametrize(
    "timestamps",
    [
        (1794898800000, 1797490800000),  # 前一日在前，当前日在后
        (1797490800000, 1794898800000),  # 反序
    ],
    ids=["stale-first", "current-first"],
)
def test_tickflow_conflicting_contributing_dates_reject_whole_packet(timestamps):
    """两个贡献行日期互相矛盾：不是单日统计包，整包放弃（None，issue #171）。"""
    fetcher = _tick_fetcher(
        [
            _tick_quote(
                symbol="600519.SH",
                last_price=10.4,
                prev_close=10.0,
                amount=1_400_000_000.0,
                timestamp=timestamps[0],
            ),
            _tick_quote(
                symbol="600036.SH",
                last_price=9.9,
                prev_close=10.0,
                amount=520_000_000.0,
                timestamp=timestamps[1],
            ),
        ]
    )

    assert fetcher.get_market_stats() is None


def test_tickflow_each_contributing_row_observed_once(monkeypatch):
    """每个实际贡献行只产生一次时间观测（金额行与价格行不重复观测）。"""
    calls = {"count": 0}
    original = TickFlowFetcher.__module__ and __import__(
        "data_provider.tickflow_fetcher", fromlist=["_quote_observation"]
    )._quote_observation

    def _counting(quote):
        calls["count"] += 1
        return original(quote)

    monkeypatch.setattr(
        "data_provider.tickflow_fetcher._quote_observation", _counting
    )
    fetcher = _tick_fetcher(
        [
            # 单行同时贡献金额与价格：旧实现会观测两次。
            _tick_quote(symbol="600519.SH"),
            # 仅金额行
            _tick_quote(symbol="600036.SH", last_price=0, prev_close=-1),
            # 仅价格行（平盘）
            _tick_quote(symbol="689009.SH", amount=None, last_price=10.0, prev_close=10.0),
        ]
    )

    packet = fetcher.get_market_stats()

    assert packet is not None
    assert packet["up_count"] == 1
    assert packet["flat_count"] == 1
    assert calls["count"] == 3  # 三个实际贡献行各观测一次


def test_tickflow_negative_or_missing_amount_with_valid_price_still_counts():
    """价格可用而行金额未知/非法（负、非有限、缺失）时照常计数并记录观测；
    真实零成交仍走既有不计数护栏。"""
    fetcher = _tick_fetcher(
        [
            _tick_quote(symbol="600519.SH", last_price=10.4, prev_close=10.0, amount=-1.0),
            _tick_quote(symbol="600036.SH", last_price=9.9, prev_close=10.0, amount=float("inf")),
            _tick_quote(symbol="689009.SH", last_price=10.0, prev_close=10.0, amount=None),
            _tick_quote(symbol="600001.SH", last_price=10.0, prev_close=10.0, amount=0.0),
        ]
    )

    packet = fetcher.get_market_stats()

    assert packet is not None
    assert packet["up_count"] == 1
    assert packet["down_count"] == 1
    assert packet["flat_count"] == 1  # 负/非有限/缺失金额不阻止价格行；真实零成交不计
    assert packet["total_amount"] is None
    assert packet["observed_at"] == "2026-12-17T15:00:00+08:00"
    assert packet["observed_trade_date"] == "2026-12-17"


def test_tickflow_malformed_first_timestamp_is_not_attributed():
    """首行时间戳畸形时不得归因，取后续有效行的观测时点。"""
    fetcher = _tick_fetcher(
        [
            _tick_quote(symbol="600519.SH", timestamp="not-a-time"),
            _tick_quote(symbol="600036.SH", last_price=9.9, prev_close=10.0, amount=520_000_000.0),
        ]
    )

    packet = fetcher.get_market_stats()

    assert packet is not None
    assert packet["observed_at"] == "2026-12-17T15:00:00+08:00"
    assert packet["observed_trade_date"] == "2026-12-17"
    assert packet["down_count"] == 1


# ---------------------------------------------------------------------------
# 管理层：整包无效继续现有有界兜底；部分包保持部分、不跨源拼接。
# ---------------------------------------------------------------------------

def _stub_fetcher(name, result):
    return SimpleNamespace(
        name=name, priority=0, get_market_stats=lambda: result
    )


def test_manager_falls_back_on_whole_invalid_packet_and_stops_on_partial():
    """TickFlow 整包无效时兜底到 efinance；部分有效包停止兜底不拼接。"""
    from data_provider.base import DataFetcherManager

    tick = _tick_fetcher(
        [_tick_quote(last_price=0, prev_close=-1, amount=1_200_000_000.0)]
    )
    partial = {
        "up_count": None,
        "down_count": None,
        "flat_count": None,
        "limit_up_count": None,
        "limit_down_count": None,
        "total_amount": 12.0,
        # 金额贡献行的时钟是该金额的源证据。
        "observed_trade_date": "2026-12-17",
        "observed_at": "2026-12-17T15:00:00+08:00",
    }
    efinance_calls = []

    def _ef_stats():
        efinance_calls.append(1)
        return {
            "up_count": 1,
            "down_count": 1,
            "flat_count": 1,
            "limit_up_count": 0,
            "limit_down_count": 0,
            "total_amount": 21.0,
            "observed_trade_date": "2026-12-17",
            "observed_at": "2026-12-17T15:00:00+08:00",
        }

    efinance = SimpleNamespace(
        name="EfinanceFetcher", priority=0, get_market_stats=_ef_stats
    )

    manager = DataFetcherManager(fetchers=[efinance])
    # 部分包：efinance 不得被调用
    with patch.object(manager, "_get_tickflow_fetcher", return_value=tick):
        assert manager.get_market_stats(purpose="t") == partial
    assert efinance_calls == []

    # 整包无效：efinance 兜底被调用
    tick._client.quotes._quotes = [
        _tick_quote(last_price=0, prev_close=-1, amount=None),
        _tick_quote(last_price="-", prev_close=0, amount="-", symbol="600036.SH"),
    ]
    with patch.object(manager, "_get_tickflow_fetcher", return_value=tick):
        stats = manager.get_market_stats(purpose="t")
    assert efinance_calls == [1]
    assert stats["up_count"] == 1
    assert stats["total_amount"] == 21.0


def test_manager_tries_next_source_on_conflicting_contributor_days():
    """贡献行交易日冲突：TickFlow 整包放弃，既有 manager 兜底到下一源。

    复审链路回归（raw → manager）：混杂陈旧/当日行的包不再以「未知观测
    日」冒充当日宽度（82/强告警反例）。
    """
    from data_provider.base import DataFetcherManager

    tick = _tick_fetcher(
        [
            _tick_quote(
                symbol="600519.SH",
                timestamp=1794898800000,  # 2026-11-17（陈旧）
            ),
            _tick_quote(
                symbol="600036.SH",
                last_price=9.9,
                prev_close=10.0,
                amount=520_000_000.0,
                # 默认时间戳 2026-12-17：与上一行构成已知矛盾
            ),
        ]
    )
    efinance = _stub_fetcher(
        "EfinanceFetcher",
        {
            "up_count": 1,
            "down_count": 1,
            "flat_count": 1,
            "limit_up_count": 0,
            "limit_down_count": 0,
            "total_amount": 21.0,
            "observed_trade_date": "2026-12-17",
            "observed_at": "2026-12-17T15:00:00+08:00",
        },
    )

    manager = DataFetcherManager(fetchers=[efinance])
    with patch.object(manager, "_get_tickflow_fetcher", return_value=tick):
        stats = manager.get_market_stats(purpose="t")

    assert stats["up_count"] == 1
    assert stats["observed_trade_date"] == "2026-12-17"


def test_genuine_undated_packet_keeps_established_usability():
    """真正无日期元数据的源：观测未知仍按今日口径可用（既有兼容不变）。"""
    from src.market_analyzer import MarketAnalyzer, MarketOverview

    analyzer = MarketAnalyzer.__new__(MarketAnalyzer)
    analyzer.profile = SimpleNamespace(has_market_stats=True)
    overview = MarketOverview(date="2026-12-17")
    overview.up_count = 82
    overview.down_count = 0
    overview.flat_count = 0
    overview.limit_up_count = 2
    overview.limit_down_count = 0
    overview.total_amount = 9000.0
    # 观测元数据未知（真正无日期列的源），未回填宿主时间。
    overview.stats_observed_trade_date = None
    overview.stats_observed_at = None

    assert analyzer._today_market_stats_usable(overview) is True
    reasons = analyzer._build_market_light_reasons_zh(overview, 80)
    assert any("上涨家数占比" in reason for reason in reasons)


def test_known_stale_packet_not_used_for_today_scores():
    """已知观测日早于报告日：数值保留展示，但不进今日宽度评分（既有护栏）。"""
    from src.market_analyzer import MarketAnalyzer, MarketOverview

    analyzer = MarketAnalyzer.__new__(MarketAnalyzer)
    analyzer.profile = SimpleNamespace(has_market_stats=True)
    overview = MarketOverview(date="2026-12-17")
    overview.up_count = 82
    overview.down_count = 0
    overview.flat_count = 0
    overview.limit_up_count = 2
    overview.limit_down_count = 0
    overview.total_amount = 9000.0
    overview.stats_observed_trade_date = "2026-12-16"
    overview.stats_observed_at = "2026-12-16T15:00:00+08:00"

    assert analyzer._today_market_stats_usable(overview) is False
    scores = analyzer._build_market_light_scores(overview)
    assert scores["dimensions"]["breadth"]["available"] is False


def test_tickflow_valid_prices_with_missing_amount_keep_counts_and_real_zero_limits():
    """价格有效而成交额缺失：家数与涨跌停真实零保留，成交额缺失。"""
    fetcher = _tick_fetcher(
        [
            _tick_quote(symbol="600519.SH", last_price=10.4, prev_close=10.0, amount=None),
            _tick_quote(symbol="600036.SH", last_price=9.9, prev_close=10.0, amount=None),
            _tick_quote(symbol="689009.SH", last_price=10.0, prev_close=10.0, amount=None),
        ]
    )

    packet = fetcher.get_market_stats()

    assert packet == {
        "up_count": 1,
        "down_count": 1,
        "flat_count": 1,
        "limit_up_count": 0,
        "limit_down_count": 0,
        "total_amount": None,
        "observed_trade_date": "2026-12-17",
        "observed_at": "2026-12-17T15:00:00+08:00",
    }
