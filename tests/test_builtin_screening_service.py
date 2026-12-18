# -*- coding: utf-8 -*-
"""内置选股服务层测试：快照获取、会话判定、持久化与读回。"""

from __future__ import annotations

import unittest
from datetime import date, datetime
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import pandas as pd

from src.storage import DatabaseManager
from src.services.screening import builtin_engine, service as screening_service


def _snapshot_frame(rows: int = 6) -> pd.DataFrame:
    records = []
    for index in range(rows):
        records.append(
            {
                "代码": f"6002{index:02d}",
                "名称": f"样本股份{index}",
                "最新价": 10.0 + index,
                "涨跌幅": 0.5,
                "成交额": 200_000_000.0 + index * 1_000_000,
                "总市值": 20_000_000_000.0 + index * 1_000_000_000,
                "流通市值": 12_000_000_000.0,
                "市盈率-动态": 8.0 + index * 0.5,
                "市净率": 1.0 + index * 0.05,
                "量比": 1.2,
                "换手率": 2.0,
                "行业": "机械",
            }
        )
    return pd.DataFrame(records)


class AkshareMarketSnapshotTest(unittest.TestCase):
    """akshare provider 的全市场快照操作。"""

    def test_get_market_snapshot_returns_raw_frame(self) -> None:
        from data_provider.akshare_fetcher import AkshareFetcher

        fetcher = AkshareFetcher()
        with patch(
            "data_provider.akshare_fetcher.fetch_full_market_spot_frame",
            return_value=_snapshot_frame(3),
        ):
            df = fetcher.get_market_snapshot()
        self.assertEqual(3, len(df))
        self.assertIn("代码", df.columns)

    def test_empty_snapshot_raises(self) -> None:
        from data_provider.akshare_fetcher import AkshareFetcher

        fetcher = AkshareFetcher()
        with patch(
            "data_provider.akshare_fetcher.fetch_full_market_spot_frame",
            return_value=pd.DataFrame(),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                fetcher.get_market_snapshot()
        self.assertIn("空", str(ctx.exception))

    def test_snapshot_failure_propagates_message(self) -> None:
        from data_provider.akshare_fetcher import AkshareFetcher

        fetcher = AkshareFetcher()
        with patch(
            "data_provider.akshare_fetcher.fetch_full_market_spot_frame",
            side_effect=RuntimeError("akshare 返回空数据"),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                fetcher.get_market_snapshot()
        self.assertIn("akshare", str(ctx.exception))


class SnapshotSessionTest(unittest.TestCase):
    """供应商会话时钟：相位与交易日来自交易日历，不是抓取墙钟。"""

    def test_intraday_session_maps_to_current_date(self) -> None:
        now = datetime(2026, 12, 18, 10, 30, 0)
        with patch(
            "src.services.screening.service.infer_market_phase", return_value="intraday"
        ), patch(
            "src.services.screening.service.get_effective_trading_date",
            return_value=date(2026, 12, 18),
        ):
            session = screening_service.resolve_snapshot_session(now=now)
        self.assertEqual("intraday", session["phase"])
        self.assertEqual("2026-12-18", session["session_date"])
        self.assertEqual(now, session["observed_at"])

    def test_calendar_failure_marks_unknown(self) -> None:
        now = datetime(2026, 12, 18, 10, 30, 0)
        with patch(
            "src.services.screening.service.infer_market_phase", return_value="unknown"
        ):
            session = screening_service.resolve_snapshot_session(now=now)
        self.assertEqual("unknown", session["phase"])


class BuiltinScreeningServiceTest(unittest.TestCase):
    """执行服务：快照 → 规则运行 → SQLite 持久化 → 读回一致。"""

    def setUp(self) -> None:
        DatabaseManager.reset_instance()
        self.db = DatabaseManager(db_url="sqlite:///:memory:")
        from src.config import Config

        self.config = Config(screening_builtin_enabled=True)

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()

    def _service(self) -> screening_service.BuiltinScreeningService:
        return screening_service.BuiltinScreeningService(self.config, db_manager=self.db)

    def _screen_with_snapshot(self, **kwargs: Any) -> Dict[str, Any]:
        svc = self._service()
        with patch.object(svc, "_fetch_snapshot_frame", return_value=_snapshot_frame(6)):
            return svc.screen(max_results=5, **kwargs)

    def test_screen_persists_and_reads_back(self) -> None:
        result = self._screen_with_snapshot()
        run_id = result["run_id"]
        self.assertTrue(run_id)
        self.assertEqual("builtin", result["engine"])
        self.assertEqual(builtin_engine.STRATEGY_VERSION, result["strategy_version"])
        self.assertTrue(result["snapshot_as_of"])
        self.assertTrue(result["session_date"])

        stored = self._service().get_run(run_id)
        self.assertIsNotNone(stored)
        self.assertEqual(run_id, stored["run_id"])
        self.assertEqual("builtin", stored["engine"])
        self.assertEqual("completed", stored["status"])
        self.assertEqual(
            result["candidate_count"],
            stored["result"]["candidate_count"],
        )
        self.assertEqual(
            result["after_filter_count"],
            stored["result"]["after_filter_count"],
        )
        params = stored["params"]
        self.assertEqual(builtin_engine.STRATEGY_VERSION, params["strategy_version"])
        self.assertEqual(builtin_engine.HARD_FILTERS, params["hard_filters"])
        self.assertEqual(
            builtin_engine.normalized_factor_weights(),
            params["effective_factor_weights"],
        )
        self.assertIn("engine_version", params)

    def test_list_runs_returns_newest_first(self) -> None:
        first = self._screen_with_snapshot()
        second = self._screen_with_snapshot()
        runs = self._service().list_runs(limit=10)
        self.assertEqual(2, len(runs))
        self.assertEqual(second["run_id"], runs[0]["run_id"])
        self.assertEqual(first["run_id"], runs[1]["run_id"])

    def test_get_run_missing_returns_none(self) -> None:
        self.assertIsNone(self._service().get_run("does-not-exist"))

    def test_persist_failure_does_not_mask_run_result(self) -> None:
        svc = self._service()
        broken_repo = MagicMock()
        broken_repo.save.side_effect = RuntimeError("db down")
        svc._repo = broken_repo
        with patch.object(svc, "_fetch_snapshot_frame", return_value=_snapshot_frame(2)):
            result = svc.screen(max_results=5)
        self.assertTrue(result["run_id"])
        self.assertTrue(
            any("persist_failed" in item for item in result["degradation"]),
            result["degradation"],
        )

    def test_engine_disabled_refuses(self) -> None:
        from src.config import Config

        config = Config(screening_builtin_enabled=False)
        svc = screening_service.BuiltinScreeningService(config, db_manager=self.db)
        with self.assertRaises(screening_service.ScreeningDisabledError):
            svc.screen(max_results=5)

    def test_market_refusal_surfaces_market_policy_error(self) -> None:
        svc = self._service()
        with patch("src.core.market_policy.get_config") as mock_config:
            mock_config.return_value.enabled_markets = ("hk",)
            with self.assertRaises(builtin_engine.MarketDisabledError):
                self._screen_with_snapshot()


if __name__ == "__main__":
    unittest.main()
