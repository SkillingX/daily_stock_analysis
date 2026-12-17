# -*- coding: utf-8 -*-
"""日线日期窗口契约（issue #168）。

验证两个真实 provider 调用路径（``YfinanceFetcher.get_daily_data`` /
``PytdxFetcher.get_daily_data``），仅在公共 SDK/transport 边界打桩：

- 闭区间 ``end_date`` 当日的已完成 bar 必须返回：yfinance 的 ``end`` 为
  排除式（文档明确），原样透传会丢 end 当日 K 线；pytdx 日线 datetime 带
  15:00 时间部分，与零点字符串比较同样丢当日 bar。
- end 之后的数据不得泄漏：SDK/原始帧可能返回窗口外行，本地选择必须兜底。
- 盘中（北京时间 15:00 收盘前）不返回当日未完成 bar；收盘后（closed
  single session）返回当日 bar；休市日回落到上一已完成交易日。
- 收盘判定经 ``get_market_now``（市场本地时区）解析，与宿主机时区无关。

桩只返回固定 provider 帧，不做任何窗口过滤；窗口契约全部由生产代码的
本地选择保证，因此帧内的 post-end 行用于验证 "no future data"。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable, List
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

BEIJING = ZoneInfo("Asia/Shanghai")

# 2026-12-14(周一) ~ 2026-12-18(周五) 均为 XSHG 交易日，12-19(周六) 休市。
DAY1 = "2026-12-14"
PREV_DAY = "2026-12-15"
END_DAY = "2026-12-16"  # 被测闭区间 end（周三交易日）
POST_END_DAY = "2026-12-17"  # 相对 END_DAY 的窗口外行
WEEKEND_END = "2026-12-19"  # 周六休市日
LAST_SESSION_BEFORE_WEEKEND = "2026-12-18"  # 周五
HOLIDAY_END = "2026-10-01"  # 国庆休市日（XSHG 日历范围内）
LAST_SESSION_BEFORE_HOLIDAY = "2026-09-30"  # 国庆前最后交易日


def _beijing(day: str, hour: int, minute: int) -> datetime:
    """市场本地时区的固定时刻（宿主机时区无关）。"""
    return datetime(
        int(day[:4]), int(day[5:7]), int(day[8:10]), hour, minute, tzinfo=BEIJING
    )


@pytest.fixture
def beijing_now(monkeypatch: pytest.MonkeyPatch) -> Callable[[datetime], None]:
    """把市场时钟源（trading_calendar.get_market_now）固定为注入时刻。"""
    import src.core.trading_calendar as trading_calendar

    def _install(fixed: datetime) -> None:
        monkeypatch.setattr(
            trading_calendar,
            "get_market_now",
            lambda market, current_time=None: fixed,
        )

    return _install


def _bar_dates(df: pd.DataFrame) -> List[str]:
    return [str(value)[:10] for value in df["date"]]


def _yahoo_frame(dates: List[str]) -> pd.DataFrame:
    """yfinance.download(multi_level_index=True) 的固定日线帧形状。"""
    index = pd.DatetimeIndex(dates)
    columns = pd.MultiIndex.from_product(
        [["Open", "High", "Low", "Close", "Volume"], ["600519.SS"]]
    )
    data = [[10.0, 11.0, 9.5, 10.5, 1000.0]] * len(dates)
    return pd.DataFrame(data, index=index, columns=columns)


def _yahoo_alt_frame(dates: List[str], *, index_values: List[str] | None = None) -> pd.DataFrame:
    """固定日线帧的其他 SDK 兼容形态。

    ``index_values=None``：扁平 ``Date`` 列 + RangeIndex；给定 ``index_values``
    时用字符串日期索引（可与行日期无关，用于注入单个坏值）。
    """
    price = {
        "Open": [10.0] * len(dates),
        "High": [11.0] * len(dates),
        "Low": [9.5] * len(dates),
        "Close": [10.5] * len(dates),
        "Volume": [1000.0] * len(dates),
    }
    if index_values is None:
        return pd.DataFrame({"Date": [f"{day} 00:00:00" for day in dates], **price})
    return pd.DataFrame(price, index=pd.Index(index_values, name="Date"))


@pytest.mark.usefixtures("offline_egress_guard")
class TestYahooDailyEndWindow:
    def _get_daily(
        self,
        monkeypatch: pytest.MonkeyPatch,
        raw_dates: List[str],
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        raw_layout: str = "multiindex",
    ) -> tuple[pd.DataFrame, List[dict]]:
        from data_provider.yfinance_fetcher import YfinanceFetcher
        import yfinance

        calls: List[dict] = []

        def fake_download(tickers, start=None, end=None, **kwargs):
            # 固定 provider 帧：start 侧按 yfinance 文档（inclusive）过滤，
            # 属 SDK 职责；end 侧不过滤——返回帧可能含 end 之后的数据，
            # 窗口上限契约由生产代码本地选择兜底（no future data）。start
            # 过滤对无法解析的行放行，不替生产代码做坏值取舍。
            calls.append({"tickers": tickers, "start": start, "end": end})
            if raw_layout == "flat_date_column":
                frame = _yahoo_alt_frame(raw_dates)
            elif raw_layout == "str_date_index":
                frame = _yahoo_alt_frame(raw_dates, index_values=raw_dates)
            elif raw_layout == "str_date_index_with_bad_value":
                # 五行帧：第三个索引值是坏值，其后仍有一行窗口外数据。
                frame = _yahoo_alt_frame(
                    ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"],
                    index_values=[DAY1, PREV_DAY, "not-a-date", END_DAY, POST_END_DAY],
                )
            else:
                frame = _yahoo_frame(raw_dates)
            if start:
                # 按行的实际日期做 start 过滤：扁平 Date 列形态用列，索引形态
                # 用索引；无法解析的行放行，不替生产代码做坏值取舍。
                if "Date" in frame.columns:
                    row_dates = pd.to_datetime(frame["Date"], errors="coerce")
                else:
                    row_dates = pd.to_datetime(frame.index, errors="coerce")
                bound = pd.Timestamp(str(start)[:10]).normalize()
                row_bound = row_dates.dt.normalize() if hasattr(row_dates, "dt") else row_dates.normalize()
                keep = row_dates.isna() | (row_bound >= bound)
                frame = frame.loc[keep]
            return frame

        monkeypatch.setattr(yfinance, "download", fake_download)
        df = YfinanceFetcher().get_daily_data(
            "600519", start_date=start_date, end_date=end_date, days=30
        )
        return df, calls

    def test_historical_end_day_bar_included_and_post_end_leak_dropped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        df, calls = self._get_daily(
            monkeypatch,
            [DAY1, PREV_DAY, END_DAY, POST_END_DAY],
            end_date=END_DAY,
        )
        # SDK 收到排除式 end（end_date + 1 天），不再原样透传闭区间日历日。
        assert calls[0]["end"] == POST_END_DAY
        dates = _bar_dates(df)
        # end 当日 bar 纳入；窗口外行（泄漏行）被本地选择过滤。
        assert dates == [DAY1, PREV_DAY, END_DAY]

    @pytest.mark.parametrize(
        "raw_layout",
        ["flat_date_column", "str_date_index", "str_date_index_with_bad_value"],
    )
    def test_post_end_leak_dropped_for_alternate_date_layouts(
        self,
        monkeypatch: pytest.MonkeyPatch,
        beijing_now: Callable[[datetime], None],
        raw_layout: str,
    ) -> None:
        beijing_now(_beijing(LAST_SESSION_BEFORE_WEEKEND, 10, 0))
        # 兼容形态（扁平 Date 列 / 字符串日期索引 / 含单个坏值的字符串索引）
        # 同样由本地夹取兜底：窗口外行不泄漏，单个坏值不使整帧放弃过滤。
        df, _ = self._get_daily(
            monkeypatch,
            [DAY1, PREV_DAY, END_DAY, POST_END_DAY],
            end_date=END_DAY,
            raw_layout=raw_layout,
        )
        assert _bar_dates(df) == [DAY1, PREV_DAY, END_DAY]

    @pytest.mark.parametrize(
        "hour, minute, expected_last, expected_sdk_end",
        [
            (14, 59, PREV_DAY, END_DAY),  # 盘中：当日未完成 bar 不纳入
            (15, 1, END_DAY, POST_END_DAY),  # 收盘后：closed single session
        ],
    )
    def test_same_day_bar_included_only_after_beijing_close(
        self,
        monkeypatch: pytest.MonkeyPatch,
        beijing_now: Callable[[datetime], None],
        hour: int,
        minute: int,
        expected_last: str,
        expected_sdk_end: str,
    ) -> None:
        beijing_now(_beijing(END_DAY, hour, minute))
        df, calls = self._get_daily(
            monkeypatch,
            [DAY1, PREV_DAY, END_DAY],
            end_date=END_DAY,
        )
        dates = _bar_dates(df)
        assert dates[-1] == expected_last
        assert POST_END_DAY not in dates
        # 盘中 SDK 请求与既有行为一致（end=当日，排除式语义滤掉当日）。
        assert calls[0]["end"] == expected_sdk_end

    def test_weekend_end_falls_back_to_last_completed_session(
        self,
        monkeypatch: pytest.MonkeyPatch,
        beijing_now: Callable[[datetime], None],
    ) -> None:
        beijing_now(_beijing(WEEKEND_END, 10, 0))
        df, calls = self._get_daily(
            monkeypatch,
            [DAY1, PREV_DAY, END_DAY, POST_END_DAY, LAST_SESSION_BEFORE_WEEKEND],
            end_date=WEEKEND_END,
        )
        dates = _bar_dates(df)
        assert dates[-1] == LAST_SESSION_BEFORE_WEEKEND
        assert calls[0]["end"] == WEEKEND_END

    def test_holiday_end_falls_back_to_last_completed_session(
        self,
        monkeypatch: pytest.MonkeyPatch,
        beijing_now: Callable[[datetime], None],
    ) -> None:
        beijing_now(_beijing(HOLIDAY_END, 10, 0))
        df, calls = self._get_daily(
            monkeypatch,
            ["2026-09-28", "2026-09-29", LAST_SESSION_BEFORE_HOLIDAY],
            end_date=HOLIDAY_END,
        )
        dates = _bar_dates(df)
        assert dates == ["2026-09-28", "2026-09-29", LAST_SESSION_BEFORE_HOLIDAY]
        assert calls[0]["end"] == HOLIDAY_END

    def test_single_closed_session_window(
        self,
        monkeypatch: pytest.MonkeyPatch,
        beijing_now: Callable[[datetime], None],
    ) -> None:
        beijing_now(_beijing(LAST_SESSION_BEFORE_WEEKEND, 10, 0))
        df, _ = self._get_daily(
            monkeypatch,
            [PREV_DAY, END_DAY, POST_END_DAY],
            start_date=END_DAY,
            end_date=END_DAY,
        )
        # 一日窗口恰好取得该已完成交易日的同一根 bar。
        assert _bar_dates(df) == [END_DAY]

    @pytest.mark.parametrize("hour, minute", [(14, 59), (15, 1)])
    def test_calendar_unavailable_never_admits_current_day_bar(
        self,
        monkeypatch: pytest.MonkeyPatch,
        beijing_now: Callable[[datetime], None],
        hour: int,
        minute: int,
    ) -> None:
        # 严格日历不可用（xcal 缺失/超范围）：无法验证今日 session 是否已完成，
        # 降级模式对当日 bar 一律保守拒绝（上限取市场本地昨日自然日）；盘中与
        # 收盘后证据相同——两种时刻下今日 bar 都不被接受，昨日 bar 不受影响。
        import src.core.trading_calendar as trading_calendar

        monkeypatch.setattr(trading_calendar, "_XCALS_AVAILABLE", False)
        beijing_now(_beijing(END_DAY, hour, minute))
        df, _ = self._get_daily(
            monkeypatch,
            [DAY1, PREV_DAY, END_DAY],
            end_date=END_DAY,
        )
        assert _bar_dates(df) == [DAY1, PREV_DAY]


class _FakeTdxApi:
    """最小 TdxHq_API 假体：get_security_bars 返回固定日线行（含 15:00）。"""

    def __init__(self, rows: List[dict]) -> None:
        self._rows = rows

    def connect(self, host: str, port: int, time_out: int = 5) -> bool:
        return True

    def disconnect(self) -> None:
        pass

    def get_security_bars(
        self, category: int, market: int, code: str, start: int, count: int
    ) -> List[dict]:
        return [dict(row) for row in self._rows]

    def to_df(self, data: List[dict]) -> pd.DataFrame:
        return pd.DataFrame(data)


def _make_tdx_api_class(rows: List[dict]) -> type:
    class _PresetTdxApi(_FakeTdxApi):
        def __init__(self, *args, **kwargs) -> None:  # type: ignore[no-untyped-def]
            super().__init__(rows)

    return _PresetTdxApi


def _tdx_rows(dates: List[str], hhmm: str = "15:00") -> List[dict]:
    """pytdx 日线行：datetime 带收盘时间部分（真实返回形状）。"""
    return [
        {
            "datetime": f"{day} {hhmm}",
            "open": 10.0,
            "high": 11.0,
            "low": 9.5,
            "close": 10.5,
            "vol": 1000,
            "amount": 10500.0,
        }
        for day in dates
    ]


@pytest.mark.usefixtures("offline_egress_guard")
class TestPytdxDailyEndWindow:
    def _get_daily(
        self,
        monkeypatch: pytest.MonkeyPatch,
        rows: List[dict],
        *,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> pd.DataFrame:
        from data_provider.pytdx_fetcher import PytdxFetcher

        fetcher = PytdxFetcher(hosts=[("127.0.0.1", 7709)])
        monkeypatch.setattr(
            fetcher, "_get_pytdx", lambda: _make_tdx_api_class(rows)
        )
        return fetcher.get_daily_data(
            "600519", start_date=start_date, end_date=end_date, days=30
        )

    def test_end_day_close_bar_included_and_post_end_dropped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        df = self._get_daily(
            monkeypatch,
            _tdx_rows([PREV_DAY, END_DAY, POST_END_DAY]),
            end_date=END_DAY,
        )
        # end 当日 15:00 收盘 bar 按自然日纳入；end 之后的数据不泄漏。
        assert _bar_dates(df) == [PREV_DAY, END_DAY]

    @pytest.mark.parametrize(
        "hour, minute, expected_last",
        [
            (14, 59, PREV_DAY),  # 盘中：当日未完成 bar 不纳入（既有行为）
            (15, 1, END_DAY),  # 收盘后：closed single session
        ],
    )
    def test_same_day_bar_included_only_after_beijing_close(
        self,
        monkeypatch: pytest.MonkeyPatch,
        beijing_now: Callable[[datetime], None],
        hour: int,
        minute: int,
        expected_last: str,
    ) -> None:
        beijing_now(_beijing(END_DAY, hour, minute))
        df = self._get_daily(
            monkeypatch,
            _tdx_rows([DAY1, PREV_DAY, END_DAY]),
            end_date=END_DAY,
        )
        dates = _bar_dates(df)
        assert dates[-1] == expected_last
        assert POST_END_DAY not in dates

    def test_weekend_end_falls_back_to_last_completed_session(
        self,
        monkeypatch: pytest.MonkeyPatch,
        beijing_now: Callable[[datetime], None],
    ) -> None:
        beijing_now(_beijing(WEEKEND_END, 10, 0))
        df = self._get_daily(
            monkeypatch,
            _tdx_rows(
                [
                    DAY1,
                    PREV_DAY,
                    END_DAY,
                    POST_END_DAY,
                    LAST_SESSION_BEFORE_WEEKEND,
                ]
            ),
            end_date=WEEKEND_END,
        )
        assert _bar_dates(df)[-1] == LAST_SESSION_BEFORE_WEEKEND

    def test_single_closed_session_window(
        self,
        monkeypatch: pytest.MonkeyPatch,
        beijing_now: Callable[[datetime], None],
    ) -> None:
        beijing_now(_beijing(LAST_SESSION_BEFORE_WEEKEND, 10, 0))
        df = self._get_daily(
            monkeypatch,
            _tdx_rows([PREV_DAY, END_DAY, POST_END_DAY]),
            start_date=END_DAY,
            end_date=END_DAY,
        )
        assert _bar_dates(df) == [END_DAY]

    @pytest.mark.parametrize("hour, minute", [(14, 59), (15, 1)])
    def test_calendar_unavailable_never_admits_current_day_bar(
        self,
        monkeypatch: pytest.MonkeyPatch,
        beijing_now: Callable[[datetime], None],
        hour: int,
        minute: int,
    ) -> None:
        # 严格日历不可用：无法验证今日 session 是否已完成，对当日 bar 一律
        # 保守拒绝（上限取市场本地昨日自然日）；昨日 bar 不受影响。
        import src.core.trading_calendar as trading_calendar

        monkeypatch.setattr(trading_calendar, "_XCALS_AVAILABLE", False)
        beijing_now(_beijing(END_DAY, hour, minute))
        df = self._get_daily(
            monkeypatch,
            _tdx_rows([PREV_DAY, END_DAY]),
            end_date=END_DAY,
        )
        assert _bar_dates(df) == [PREV_DAY]

    def test_missing_nat_row_filtered_valid_bars_retained(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 混合批次：可解析缺失行（None→NaT）按既有基线过滤，有效 bar 保留、
        # 窗口上限语义不受影响；完全畸形值仍由 to_datetime 抛错走换源契约。
        rows = _tdx_rows([PREV_DAY, END_DAY])
        missing = dict(rows[0])
        missing["datetime"] = None
        df = self._get_daily(
            monkeypatch,
            [rows[0], missing, rows[1]],
            end_date=END_DAY,
        )
        assert _bar_dates(df) == [PREV_DAY, END_DAY]

    def test_malformed_datetime_string_still_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from data_provider.base import DataFetchError

        rows = _tdx_rows([PREV_DAY, END_DAY])
        rows[-1]["datetime"] = "not-a-timestamp"
        with pytest.raises(DataFetchError):
            self._get_daily(monkeypatch, rows, end_date=END_DAY)


@pytest.mark.usefixtures("offline_egress_guard")
class TestLoadHistoryWindowContract:
    """正常 loader 的 fresh 取数与缓存命中取同一根已完成日线（issue #168）。

    真实临时 SQLite + 真实 DataFetcherManager/PytdxFetcher（仅 stub pytdx
    SDK/transport 与本地 DB/manager 接线）：fresh 路径（DB 空）与缓存命中
    路径的窗口一致，缓存中的 distinct future row 不进入结果。
    """

    @pytest.mark.parametrize(
        "hour, minute, expected_session, future_day",
        [
            (14, 59, PREV_DAY, END_DAY),  # 盘中：会话日是上一已完成交易日
            (15, 1, END_DAY, POST_END_DAY),  # 收盘后：当日即会话日（一日对照）
        ],
    )
    def test_fresh_fetch_and_cached_hit_agree_on_session_bar(
        self,
        monkeypatch: pytest.MonkeyPatch,
        beijing_now: Callable[[datetime], None],
        tmp_path: Path,
        hour: int,
        minute: int,
        expected_session: str,
        future_day: str,
    ) -> None:
        from data_provider.base import DataFetcherManager
        from data_provider.pytdx_fetcher import PytdxFetcher
        from src.services.history_loader import load_history_df
        from src.storage import DatabaseManager

        beijing_now(_beijing(END_DAY, hour, minute))
        fetcher = PytdxFetcher(hosts=[("127.0.0.1", 7709)])
        monkeypatch.setattr(
            fetcher,
            "_get_pytdx",
            lambda: _make_tdx_api_class(_tdx_rows([DAY1, PREV_DAY, END_DAY])),
        )
        monkeypatch.setattr(
            "src.services.history_loader._get_fetcher_manager",
            lambda: DataFetcherManager(fetchers=[fetcher]),
        )
        # DatabaseManager.__new__ 是类级单例：置空 _instance 让 db_url 生效，
        # monkeypatch 结束后自动恢复原值；tmp_path 对各参数化共享目录。
        monkeypatch.setattr(DatabaseManager, "_instance", None)
        temp_db = DatabaseManager(db_url=f"sqlite:///{tmp_path}/daily_window.db")
        monkeypatch.setattr("src.storage.get_db", lambda: temp_db)

        # fresh provider-miss：DB 为空，经真实 manager 与 pytdx 窗口取数，
        # 会话日 bar 在窗口末尾。
        fresh, fresh_source = load_history_df("600519", days=30, min_records=1)
        assert fresh is not None
        assert fresh_source == "PytdxFetcher"
        assert _bar_dates(fresh)[-1] == expected_session

        # 写入真实缓存并追加一条 distinct future row（会话日之后）。
        temp_db.save_daily_data(fresh, "600519", data_source=fresh_source)
        temp_db.save_daily_data(
            pd.DataFrame(
                [
                    {
                        "date": future_day,
                        "open": 11.0,
                        "high": 12.0,
                        "low": 10.5,
                        "close": 11.5,
                        "volume": 2000.0,
                        "amount": 23000.0,
                    }
                ]
            ),
            "600519",
            data_source=fresh_source,
        )

        # cached hit：窗口与 fresh 一致，future row 不进入结果。
        cached, cached_source = load_history_df("600519", days=30, min_records=1)
        assert cached_source == "db_cache"
        assert _bar_dates(cached) == _bar_dates(fresh)
        assert future_day not in _bar_dates(cached)
