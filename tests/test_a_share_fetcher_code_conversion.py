# -*- coding: utf-8 -*-
"""
Regression tests for provider-side A-share stock code conversion.
"""

import unittest
from unittest.mock import MagicMock, patch

import pandas as pd

from data_provider.base import DataFetcherManager, normalize_stock_code
from data_provider.baostock_fetcher import BaostockFetcher
from data_provider.pytdx_fetcher import PytdxFetcher
from data_provider.tushare_fetcher import TushareFetcher
from data_provider.yfinance_fetcher import YfinanceFetcher


class _RecordingDailyFetcher:
    name = "RecordingDailyFetcher"
    priority = 1

    def __init__(self) -> None:
        self.calls = []

    def get_daily_data(self, stock_code: str, *args, **kwargs) -> pd.DataFrame:
        self.calls.append(stock_code)
        return pd.DataFrame({"date": ["2026-05-22"], "close": [10.0]})


class TestDataFetcherManagerAShareCodes(unittest.TestCase):
    def test_get_daily_data_keeps_user_contract_as_bare_stock_code(self) -> None:
        fetcher = _RecordingDailyFetcher()
        manager = DataFetcherManager(fetchers=[fetcher])

        df, source = manager.get_daily_data("601888", days=1)

        self.assertFalse(df.empty)
        self.assertEqual(source, "RecordingDailyFetcher")
        self.assertEqual(fetcher.calls, ["601888"])


class TestBaostockAShareCodeConversion(unittest.TestCase):
    def test_convert_bare_stock_codes_to_baostock_format(self) -> None:
        fetcher = BaostockFetcher()

        self.assertEqual(fetcher._convert_stock_code("601888"), "sh.601888")
        self.assertEqual(fetcher._convert_stock_code("600519"), "sh.600519")
        self.assertEqual(fetcher._convert_stock_code("605499"), "sh.605499")
        self.assertEqual(fetcher._convert_stock_code("688981"), "sh.688981")
        self.assertEqual(fetcher._convert_stock_code("689009"), "sh.689009")
        # 未分配的 60/68 段不按沪市宽前缀路由，维持既有默认深市行为。
        self.assertEqual(fetcher._convert_stock_code("609999"), "sz.609999")
        self.assertEqual(fetcher._convert_stock_code("680001"), "sz.680001")
        self.assertEqual(fetcher._convert_stock_code("000001"), "sz.000001")
        self.assertEqual(fetcher._convert_stock_code("001979"), "sz.001979")
        self.assertEqual(fetcher._convert_stock_code("003816"), "sz.003816")
        self.assertEqual(fetcher._convert_stock_code("300750"), "sz.300750")
        self.assertEqual(fetcher._convert_stock_code("301012"), "sz.301012")

    def test_convert_bare_etf_codes_to_baostock_format(self) -> None:
        fetcher = BaostockFetcher()

        self.assertEqual(fetcher._convert_stock_code("510050"), "sh.510050")
        self.assertEqual(fetcher._convert_stock_code("159919"), "sz.159919")

    def test_convert_suffix_code_uses_internal_provider_format(self) -> None:
        fetcher = BaostockFetcher()

        self.assertEqual(fetcher._convert_stock_code("600519.SH"), "sh.600519")
        self.assertEqual(fetcher._convert_stock_code("000001.SZ"), "sz.000001")

    def test_convert_prefix_code_preserves_explicit_exchange_hint(self) -> None:
        fetcher = BaostockFetcher()

        self.assertEqual(fetcher._convert_stock_code("SH000001"), "sh.000001")
        self.assertEqual(fetcher._convert_stock_code("SH.000001"), "sh.000001")
        self.assertEqual(fetcher._convert_stock_code("SZ600519"), "sz.600519")
        self.assertEqual(fetcher._convert_stock_code("SZ.600519"), "sz.600519")
        self.assertEqual(fetcher._convert_stock_code("ss.600519"), "sh.600519")


class TestPytdxAShareCodeConversion(unittest.TestCase):
    def test_get_market_code_for_bare_stock_codes(self) -> None:
        fetcher = PytdxFetcher(hosts=[])

        self.assertEqual(fetcher._get_market_code("601888"), (1, "601888"))
        self.assertEqual(fetcher._get_market_code("688981"), (1, "688981"))
        self.assertEqual(fetcher._get_market_code("000001"), (0, "000001"))
        self.assertEqual(fetcher._get_market_code("300750"), (0, "300750"))

    def test_get_market_code_routes_shanghai_etfs_to_sh_and_shenzhen_etfs_to_sz(self) -> None:
        fetcher = PytdxFetcher(hosts=[])

        for sh_etf in ("510050", "510300", "520500", "560000", "588000"):
            self.assertEqual(fetcher._get_market_code(sh_etf), (1, sh_etf))

        for sz_etf in ("159919", "161005", "184801"):
            self.assertEqual(fetcher._get_market_code(sz_etf), (0, sz_etf))

        # 显式交易所提示继续覆盖前缀默认值。
        self.assertEqual(fetcher._get_market_code("SZ510300"), (0, "510300"))
        self.assertEqual(fetcher._get_market_code("510300.SH"), (1, "510300"))

    def test_get_market_code_preserves_explicit_exchange_hint(self) -> None:
        fetcher = PytdxFetcher(hosts=[])

        self.assertEqual(fetcher._get_market_code("SH000001"), (1, "000001"))
        self.assertEqual(fetcher._get_market_code("SH.000001"), (1, "000001"))
        self.assertEqual(fetcher._get_market_code("SZ600519"), (0, "600519"))
        self.assertEqual(fetcher._get_market_code("SZ.600519"), (0, "600519"))
        self.assertEqual(fetcher._get_market_code("ss.600519"), (1, "600519"))


class TestTushareAShareCodeConversion(unittest.TestCase):
    def test_convert_bare_stock_codes_to_tushare_format(self) -> None:
        fetcher = TushareFetcher()

        self.assertEqual(fetcher._convert_stock_code("605499"), "605499.SH")
        self.assertEqual(fetcher._convert_stock_code("689009"), "689009.SH")
        self.assertEqual(fetcher._convert_stock_code("001979"), "001979.SZ")
        self.assertEqual(fetcher._convert_stock_code("003816"), "003816.SZ")
        self.assertEqual(fetcher._convert_stock_code("301012"), "301012.SZ")

    def test_convert_prefix_code_preserves_explicit_exchange_hint(self) -> None:
        fetcher = TushareFetcher()

        self.assertEqual(fetcher._convert_stock_code("SH000001"), "000001.SH")
        self.assertEqual(fetcher._convert_stock_code("SH.000001"), "000001.SH")
        self.assertEqual(fetcher._convert_stock_code("SZ600519"), "600519.SZ")
        self.assertEqual(fetcher._convert_stock_code("SZ.600519"), "600519.SZ")
        self.assertEqual(fetcher._convert_stock_code("ss.600519"), "600519.SH")


class TestYfinanceAShareCodeConversion(unittest.TestCase):
    def test_convert_bare_stock_codes_to_yahoo_format(self) -> None:
        fetcher = YfinanceFetcher()

        self.assertEqual(fetcher._convert_stock_code("600519"), "600519.SS")
        self.assertEqual(fetcher._convert_stock_code("603288"), "603288.SS")
        self.assertEqual(fetcher._convert_stock_code("605499"), "605499.SS")
        self.assertEqual(fetcher._convert_stock_code("688981"), "688981.SS")
        self.assertEqual(fetcher._convert_stock_code("689009"), "689009.SS")
        self.assertEqual(fetcher._convert_stock_code("000001"), "000001.SZ")
        self.assertEqual(fetcher._convert_stock_code("002594"), "002594.SZ")
        self.assertEqual(fetcher._convert_stock_code("300750"), "300750.SZ")

    def test_convert_suffixed_shanghai_code(self) -> None:
        fetcher = YfinanceFetcher()

        self.assertEqual(fetcher._convert_stock_code("605499.SH"), "605499.SS")
        self.assertEqual(fetcher._convert_stock_code("689009.SH"), "689009.SS")

    def test_new_shanghai_prefixes_do_not_log_fallback_warning(self) -> None:
        fetcher = YfinanceFetcher()

        with self.assertNoLogs("data_provider.yfinance_fetcher", level="WARNING"):
            for code in ("605499", "689009"):
                fetcher._convert_stock_code(code)


class TestPublicDailyEntryTransmitsProviderSymbols(unittest.TestCase):
    """公共 get_daily_data 入口向各数据源传输正确归属的代码（stub 远程 SDK）。"""

    START, END = "2026-03-16", "2026-03-18"

    @staticmethod
    def _yahoo_frame() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "Open": [10.0, 10.1],
                "High": [10.2, 10.3],
                "Low": [9.9, 10.0],
                "Close": [10.1, 10.2],
                "Volume": [1000, 1100],
            },
            index=pd.DatetimeIndex(["2026-03-16", "2026-03-17"]),
        )

    def test_yfinance_daily_entry_sends_605_and_689_as_shanghai(self) -> None:
        fetcher = YfinanceFetcher()

        with patch("yfinance.download", return_value=self._yahoo_frame()) as download:
            for code in ("605499", "689009"):
                df = fetcher.get_daily_data(code, start_date=self.START, end_date=self.END)
                self.assertFalse(df.empty)

        self.assertEqual(
            [call.kwargs["tickers"] for call in download.call_args_list],
            ["605499.SS", "689009.SS"],
        )

    def test_tushare_daily_entry_sends_689_as_shanghai(self) -> None:
        fetcher = TushareFetcher()
        api = MagicMock()
        api.daily.return_value = pd.DataFrame(
            {
                "ts_code": ["689009.SH", "689009.SH"],
                "trade_date": ["20260317", "20260318"],
                "open": [10.0, 10.1],
                "high": [10.2, 10.3],
                "low": [9.9, 10.0],
                "close": [10.1, 10.2],
                "pre_close": [10.0, 10.1],
                "change": [0.1, 0.1],
                "pct_chg": [1.0, 0.99],
                "vol": [100.0, 110.0],
                "amount": [1010.0, 1122.0],
            }
        )
        fetcher._api = api

        df = fetcher.get_daily_data("689009", start_date=self.START, end_date=self.END)

        self.assertFalse(df.empty)
        self.assertEqual(api.daily.call_args.kwargs["ts_code"], "689009.SH")

    def test_baostock_daily_entry_sends_689_as_shanghai(self) -> None:
        fetcher = BaostockFetcher()
        rs = MagicMock()
        rs.error_code = "0"
        rs.error_msg = ""
        rs.fields = ["date", "open", "high", "low", "close", "volume", "amount", "pctChg"]
        rs.next.side_effect = [True, True, False]
        rs.get_row_data.side_effect = [
            ["2026-03-17", "10.0", "10.2", "9.9", "10.1", "1000", "10100", "1.0"],
            ["2026-03-18", "10.1", "10.3", "10.0", "10.2", "1100", "11220", "0.99"],
        ]
        bs = MagicMock()
        bs.query_history_k_data_plus.return_value = rs
        session = MagicMock()
        session.__enter__.return_value = bs
        session.__exit__.return_value = False

        with patch.object(fetcher, "_baostock_session", return_value=session):
            df = fetcher.get_daily_data("689009", start_date=self.START, end_date=self.END)

        self.assertFalse(df.empty)
        self.assertEqual(
            bs.query_history_k_data_plus.call_args.kwargs["code"], "sh.689009"
        )

    def test_pytdx_daily_entry_sends_bare_shanghai_etf_to_sh_market(self) -> None:
        fetcher = PytdxFetcher(hosts=[])
        bars = [
            {
                "datetime": "2026-03-16 15:00",
                "open": 10.0,
                "high": 10.2,
                "low": 9.9,
                "close": 10.1,
                "vol": 100,
                "amount": 1010.0,
            },
            {
                "datetime": "2026-03-17 15:00",
                "open": 10.1,
                "high": 10.3,
                "low": 10.0,
                "close": 10.2,
                "vol": 110,
                "amount": 1122.0,
            },
        ]
        api = MagicMock()
        api.get_security_bars.return_value = bars
        api.to_df.return_value = pd.DataFrame(bars)
        session = MagicMock()
        session.__enter__.return_value = api
        session.__exit__.return_value = False

        with patch.object(fetcher, "_pytdx_session", return_value=session):
            df = fetcher.get_daily_data("510300", start_date=self.START, end_date=self.END)

        self.assertFalse(df.empty)
        self.assertEqual(api.get_security_bars.call_args.kwargs["market"], 1)
        self.assertEqual(api.get_security_bars.call_args.kwargs["code"], "510300")


class TestNormalizeStockCode(unittest.TestCase):
    def test_normalize_prefixed_dot_code(self) -> None:
        self.assertEqual(normalize_stock_code("SH.600519"), "600519")
        self.assertEqual(normalize_stock_code("sh.600519"), "600519")
        self.assertEqual(normalize_stock_code("SZ.000001"), "000001")
        self.assertEqual(normalize_stock_code("sz.000001"), "000001")
        self.assertEqual(normalize_stock_code("BJ.920748"), "920748")


if __name__ == "__main__":
    unittest.main()
