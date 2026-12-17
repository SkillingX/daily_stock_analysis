# -*- coding: utf-8 -*-
"""盘中 overlay 对缺失量的语义（issue #170 复审）。

非 Tencent 报价量缺失（None）不得在 overlay 里变成真实 0（停牌）：
- 追加与当日替换两条路径都保持缺失（NaN），真零保持 0；
- 端到端 analyzer：AkShare EM ``成交量=None`` 与 ``0`` 不再输出相同的
  ``0.0`` 量比 / ``SHRINK_VOLUME_DOWN``「洗盘」判词；真零仍保留其含义；
- 普通路径与 Agent 路径（``_merge_today_realtime_bar``）的技术输出一致；
- 被替换 live bar 的 realtime 上下文不残留历史行的陈旧量比，且不改动
  调用方传入的已保存历史序列。
"""

import pandas as pd

from src.core.pipeline import StockAnalysisPipeline
from src.stock_analyzer import VolumeStatus


def _pipeline() -> StockAnalysisPipeline:
    p = StockAnalysisPipeline.__new__(StockAnalysisPipeline)
    from types import SimpleNamespace

    p.config = SimpleNamespace(enable_realtime_technical_indicators=True)
    return p


def _history_df(rows: int = 5) -> pd.DataFrame:
    # 末行固定为 2024-06-16（冻结市场时钟 06-17 的上一自然日）：
    # 多行帧也走「追加当日 bar」路径，与单行帧同一场景；date 用与
    # overlay 追加行一致的 datetime.date，避免混合类型排序崩溃。
    return pd.DataFrame(
        [
            {
                "code": "600519",
                "date": (
                    pd.Timestamp("2024-06-16") - pd.Timedelta(days=rows - 1 - i)
                ).date(),
                "open": 10.0,
                "high": 10.5,
                "low": 9.5,
                "close": 10.0,
                "volume": 1000.0,
                "amount": 1.0e7,
                "pct_chg": 0.5,
            }
            for i in range(rows)
        ]
    )


def _quote(volume, *, source="akshare_em"):
    from types import SimpleNamespace

    return SimpleNamespace(
        price=10.2,
        open_price=10.0,
        high=10.4,
        low=9.9,
        volume=volume,
        amount=1.1e7,
        change_pct=2.0,
        source=source,
    )


def _freeze_cn_clock(monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    frozen = datetime(2024, 6, 17, 9, 40, tzinfo=ZoneInfo("Asia/Shanghai"))

    def _frozen(market, current_time=None):
        return current_time if current_time is not None else frozen

    # pipeline 在模块级导入 get_market_now，须 patch 其命名空间。
    monkeypatch.setattr("src.core.pipeline.get_market_now", _frozen)
    monkeypatch.setattr("src.core.trading_calendar.get_market_now", _frozen)
    return frozen.date()


def test_missing_volume_appended_not_fabricated_zero(monkeypatch):
    _freeze_cn_clock(monkeypatch)
    monkeypatch.setattr("src.core.pipeline.is_market_open", lambda m, d: True)
    monkeypatch.setattr(
        "src.core.pipeline.get_market_for_stock", lambda code: "cn"
    )

    df = _history_df()
    result = _pipeline()._augment_historical_with_realtime(df, _quote(None), "600519")

    assert len(result) == 6
    assert pd.isna(result.iloc[-1]["volume"])  # 缺失保持缺失
    assert result.iloc[-1]["close"] == 10.2  # 价格仍可用
    assert float(result.iloc[0]["volume"]) == 1000.0  # 历史行原样


def test_genuine_zero_volume_stays_zero(monkeypatch):
    _freeze_cn_clock(monkeypatch)
    monkeypatch.setattr("src.core.pipeline.is_market_open", lambda m, d: True)
    monkeypatch.setattr(
        "src.core.pipeline.get_market_for_stock", lambda code: "cn"
    )

    df = _history_df()
    result = _pipeline()._augment_historical_with_realtime(df, _quote(0), "600519")

    assert len(result) == 6
    assert float(result.iloc[-1]["volume"]) == 0.0


def test_same_day_replacement_writes_zero_and_missing_without_truthiness_gate(
    monkeypatch,
):
    _freeze_cn_clock(monkeypatch)
    monkeypatch.setattr("src.core.pipeline.is_market_open", lambda m, d: True)
    monkeypatch.setattr(
        "src.core.pipeline.get_market_for_stock", lambda code: "cn"
    )

    for quote_volume, expected in ((0, 0.0), (None, "keep_stored")):
        df = _history_df()
        df.loc[df.index[-1], "date"] = pd.Timestamp("2024-06-17").date()  # 当日已入库
        df.loc[df.index[-1], "volume"] = 10000.0  # 17:00 已落库的完整日量
        df.attrs["price_change_ratio"] = -3.3  # 模拟历史行遗留的陈旧比值
        saved_before = df.copy()
        result = _pipeline()._augment_historical_with_realtime(
            df, _quote(quote_volume), "600519"
        )
        assert len(result) == 5
        if expected == "keep_stored":
            # 报价量缺失：同日存量合格量保留（收盘后完整日量不被 NaN 抹掉）。
            assert float(result.iloc[-1]["volume"]) == 10000.0
        else:
            assert float(result.iloc[-1]["volume"]) == expected
        # 调用方的历史序列未被改动。
        assert float(saved_before.iloc[-1]["volume"]) == 10000.0
        assert float(df.iloc[-1]["volume"]) == 10000.0
        assert saved_before.attrs.get("price_change_ratio") == -3.3


def test_same_day_unqualified_stored_volume_not_carried_forward(monkeypatch):
    """报价量缺失且存量当日量不合格（负值）：置缺失，不保留坏值。"""
    _freeze_cn_clock(monkeypatch)
    monkeypatch.setattr("src.core.pipeline.is_market_open", lambda m, d: True)
    monkeypatch.setattr(
        "src.core.pipeline.get_market_for_stock", lambda code: "cn"
    )

    df = _history_df()
    df.loc[df.index[-1], "date"] = pd.Timestamp("2024-06-17").date()
    df.loc[df.index[-1], "volume"] = -5.0  # 不合格存量
    result = _pipeline()._augment_historical_with_realtime(
        df, _quote(None), "600519"
    )
    assert len(result) == 5
    assert pd.isna(result.iloc[-1]["volume"])  # 坏值不前向携带


def test_missing_vs_zero_differ_in_end_to_end_analyzer(monkeypatch):
    """AkShare EM ``成交量=None`` 与 ``0`` 不得输出相同的缩量判词。"""
    _freeze_cn_clock(monkeypatch)
    monkeypatch.setattr("src.core.pipeline.is_market_open", lambda m, d: True)
    monkeypatch.setattr(
        "src.core.pipeline.get_market_for_stock", lambda code: "cn"
    )
    from src.stock_analyzer import StockTrendAnalyzer

    analyzer = StockTrendAnalyzer()

    missing = analyzer.analyze(
        _pipeline()._augment_historical_with_realtime(
            _history_df(rows=22), _quote(None), "600519"
        ),
        "600519",
    )
    assert missing.volume_ratio_5d is None
    assert missing.volume_status is VolumeStatus.UNAVAILABLE
    assert "缩量" not in missing.volume_trend

    zero = analyzer.analyze(
        _pipeline()._augment_historical_with_realtime(
            _history_df(rows=22), _quote(0), "600519"
        ),
        "600519",
    )
    assert zero.volume_ratio_5d == 0.0  # 真零保留停牌语义
    assert zero.volume_status is VolumeStatus.SHRINK_VOLUME_UP  # 价格上涨方向


def test_agent_overlay_missing_volume_not_fabricated_zero(monkeypatch):
    """Agent 技术输出（_merge_today_realtime_bar）与普通路径同语义。"""
    from src.agent.tools.analysis_tools import _merge_today_realtime_bar
    from unittest.mock import patch

    _freeze_cn_clock(monkeypatch)
    monkeypatch.setattr(
        "src.core.trading_calendar.is_market_open", lambda m, d: True
    )
    monkeypatch.setattr(
        "src.core.trading_calendar.get_market_for_stock", lambda code: "cn"
    )

    df = _history_df()
    with patch(
        "src.agent.tools.data_tools._get_fetcher_manager"
    ) as mock_mgr:
        mock_mgr.return_value.get_realtime_quote.return_value = _quote(None)
        merged = _merge_today_realtime_bar("600519", df)

    assert len(merged) == 6
    assert pd.isna(merged.iloc[-1]["volume"])
    assert float(merged.iloc[-1]["close"]) == 10.2

    from src.stock_analyzer import StockTrendAnalyzer

    trend = StockTrendAnalyzer().analyze(merged, "600519")
    assert trend.volume_ratio_5d is None
    assert trend.volume_status is VolumeStatus.UNAVAILABLE
