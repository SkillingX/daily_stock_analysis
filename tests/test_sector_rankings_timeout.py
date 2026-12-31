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

    def call(func, fetch, *, call_name, timeout, auth, deadline, **kwargs):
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


def test_budget_too_short_for_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    fetcher = module.AkshareFetcher(0.35, 0.35)
    monkeypatch.setattr(module.time, "sleep", lambda _: pytest.fail("past deadline"))
    token = request_deadline.set(time.monotonic() + 0.05)
    try:
        assert fetcher.get_sector_rankings() is None
    finally:
        request_deadline.reset(token)


@pytest.mark.parametrize("context", ["parent", "direct", "scheduler"])
def test_stop_during_jitter_prevents_dispatch_and_fallback(monkeypatch: pytest.MonkeyPatch, context: str) -> None:
    import threading
    from data_provider.base import DataFetcherManager
    from src.core.research_run import ResearchRun, ResearchStopped, current_research, parent_cancel_check
    from src.scheduler import current_stop_event

    run = ResearchRun(30)
    stop = threading.Event()
    scope, value = {"parent": (parent_cancel_check, run.check),
                    "direct": (current_research, run), "scheduler": (current_stop_event, stop)}[context]
    manager = DataFetcherManager.__new__(DataFetcherManager)
    manager._fetchers = [module.AkshareFetcher(0, 0), module.AkshareFetcher(0, 0)]
    monkeypatch.setattr(module.time, "sleep", lambda _: stop.set() if context == "scheduler" else run.stop("cancelled"))
    monkeypatch.setattr(module, "_akshare_call_with_timeout", lambda *a, **kw: pytest.fail("post-stop dispatch"))
    token = scope.set(value)
    try:
        if context == "scheduler":
            assert manager.get_sector_rankings() == ([], [])
        else:
            with pytest.raises(ResearchStopped):
                manager.get_sector_rankings()
    finally:
        scope.reset(token)


@pytest.mark.parametrize("auth", [False, True])
def test_sector_worker_restores_patch_mode_and_deadline(monkeypatch: pytest.MonkeyPatch, auth: bool) -> None:
    modes: list[bool] = []
    monkeypatch.setattr(module, "eastmoney_patch", lambda *, budget_only: modes.append(budget_only))
    deadline = time.monotonic() + 1
    previous = request_deadline.get()

    def fetch() -> pd.DataFrame:
        assert request_deadline.get() == deadline
        return pd.DataFrame()

    module._sector_frame(fetch, auth=auth, deadline=deadline)
    assert modes == [not auth]
    assert request_deadline.get() == previous
