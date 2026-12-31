"""行业排行共享等待时间，慢请求在进程边界被回收。"""
import multiprocessing
import time

import pandas as pd
import pytest

from data_provider import akshare_fetcher as module
from src.patches.eastmoney_patch import request_deadline


def _stalled_sina(*, indicator: str) -> None:
    assert indicator == "行业"
    time.sleep(60)


def test_stalled_sina_is_reaped(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    import akshare as ak

    fetcher = module.AkshareFetcher(0, 0)
    monkeypatch.setattr(module, "_SECTOR_RANKINGS_TIMEOUT", 3.0)
    monkeypatch.setattr(ak, "stock_board_industry_name_em", pd.DataFrame)
    monkeypatch.setattr(ak, "stock_sector_spot", _stalled_sina)
    start = time.monotonic()
    assert fetcher.get_sector_rankings() is None
    assert time.monotonic() - start < 10
    assert "ak.stock_sector_spot 调用超过" in caplog.text
    assert not any(p.name.startswith("akshare-ak.stock_") for p in multiprocessing.active_children())


def test_fallback_order_and_parent_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    fetcher = module.AkshareFetcher(0, 0)

    def call(func, *, call_name, timeout, **kwargs):
        calls.append(call_name)
        assert 0 < timeout <= 10
        if len(calls) == 1:
            raise TimeoutError()
        assert kwargs == {"indicator": "行业"}
        return pd.DataFrame({"板块": ["甲", "乙"], "涨跌幅": [-1, 2]})

    monkeypatch.setattr(module, "_akshare_call_with_timeout", call)
    token = request_deadline.set(time.monotonic() + 10)
    try:
        result = fetcher.get_sector_rankings(1)
        assert result == ([{"name": "乙", "change_pct": 2}], [{"name": "甲", "change_pct": -1}])
        request_deadline.set(time.monotonic() - 1)
        assert fetcher.get_sector_rankings() is None
        assert calls == ["ak.stock_board_industry_name_em", "ak.stock_sector_spot"]
    finally:
        request_deadline.reset(token)
