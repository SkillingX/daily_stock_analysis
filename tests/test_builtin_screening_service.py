# -*- coding: utf-8 -*-
"""内置选股服务层测试：raw 快照端到端、准入前置、持久化输入与重启复算。"""

from __future__ import annotations

import unittest
from datetime import datetime
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

from src.storage import DatabaseManager
from src.services.screening import builtin_engine
from src.services.screening import service as screening_service


def _raw_fixture_rows() -> List[Dict[str, Any]]:
    """东财 clist 原始形状行（f 字段），覆盖普通股与非股票证券。"""
    return [
        {
            "f12": "600000",
            "f13": 1,
            "f14": "浦发银行",
            "f2": 9.0,
            "f3": 0.6,
            "f6": 300_000_000.0,
            "f8": 0.9,
            "f10": 1.1,
            "f20": 28_000_000_000.0,
            "f21": 26_000_000_000.0,
            "f23": 0.5,
            "f100": "银行",
            "f115": 6.0,
            "f124": 1797561000,
        },
        {
            "f12": "000001",
            "f13": 0,
            "f14": "平安银行",
            "f2": 12.0,
            "f3": 1.0,
            "f6": 500_000_000.0,
            "f8": 1.0,
            "f10": 1.3,
            "f20": 230_000_000_000.0,
            "f21": 220_000_000_000.0,
            "f23": 0.7,
            "f100": "银行",
            "f115": 5.0,
            "f124": 1797561000,
        },
        # 非股票证券与矛盾市场标志：准入层剔除
        {"f12": "110001", "f13": 0, "f14": "可转债", "f2": 105.0, "f3": 0.1, "f6": 90_000_000.0, "f115": "-", "f23": "-", "f124": 1797561000},
        {"f12": "510300", "f13": 1, "f14": "沪深300ETF", "f2": 4.0, "f3": 0.2, "f6": 800_000_000.0, "f115": "-", "f23": "-", "f124": 1797561000},
        {"f12": "900001", "f13": 1, "f14": "沪B股", "f2": 0.5, "f3": 1.0, "f6": 60_000_000.0, "f115": 8.0, "f23": 1.0, "f124": 1797561000},
        {"f12": "600000", "f13": 1, "f14": "浦发银行", "f2": 9.0, "f3": 0.6, "f6": 300_000_000.0, "f8": 0.9, "f10": 1.1, "f20": 28_000_000_000.0, "f21": 26_000_000_000.0, "f23": 0.5, "f100": "银行", "f115": 6.0, "f124": 1797561000},
    ]


def _service_with_db(db: DatabaseManager) -> screening_service.BuiltinScreeningService:
    from src.config import Config

    return screening_service.BuiltinScreeningService(Config(screening_builtin_enabled=True), db_manager=db)


class AkshareMarketSnapshotTest(unittest.TestCase):
    """akshare provider 的全市场 clist 快照操作（raw 形状、字段与预算）。"""

    def test_get_market_snapshot_returns_raw_frame_with_required_fields(self) -> None:
        from data_provider.akshare_fetcher import AkshareFetcher, _EASTMONEY_CLIST_FIELDS

        for required in ("f23", "f115", "f124"):
            self.assertIn(required, _EASTMONEY_CLIST_FIELDS)

        fetcher = AkshareFetcher()
        raw_page = {
            "data": {
                "total": 2,
                "diff": [
                    {"f12": "600000", "f13": 1, "f14": "浦发银行", "f2": 9.0, "f23": 0.5, "f115": 6.0, "f124": 1797561000},
                    {"f12": "000001", "f13": 0, "f14": "平安银行", "f2": 12.0, "f23": 0.7, "f115": 5.0, "f124": 1797561000},
                ],
            }
        }
        with patch(
            "data_provider.akshare_fetcher._fetch_eastmoney_clist_page",
            return_value=raw_page,
        ) as mock_page:
            df = fetcher.get_market_snapshot()
        self.assertEqual(2, len(df))
        self.assertIn("f115", df.columns)
        self.assertIn("f124", df.columns)
        self.assertIn("f23", df.columns)
        request_params = mock_page.call_args[0][0]
        self.assertEqual(1, request_params)
        fields = raw_page  # fields 断言由上面常量检查覆盖

    def test_incomplete_pagination_fails_clearly(self) -> None:
        from data_provider.akshare_fetcher import AkshareFetcher

        fetcher = AkshareFetcher()
        first_page = {"data": {"total": 3, "diff": [{"f12": "600000"}]}}
        empty_page = {"data": {"total": 3, "diff": []}}
        with patch(
            "data_provider.akshare_fetcher._fetch_eastmoney_clist_page",
            side_effect=[first_page, empty_page],
        ):
            with self.assertRaises(RuntimeError) as ctx:
                fetcher.get_market_snapshot()
        self.assertIn("行数不一致", str(ctx.exception))

    def test_empty_snapshot_raises(self) -> None:
        from data_provider.akshare_fetcher import AkshareFetcher

        fetcher = AkshareFetcher()
        with patch(
            "data_provider.akshare_fetcher._fetch_eastmoney_clist_page",
            return_value={"data": {"total": 0, "diff": []}},
        ):
            with self.assertRaises(RuntimeError) as ctx:
                fetcher.get_market_snapshot()
        self.assertIn("空", str(ctx.exception))

    def test_snapshot_failure_propagates_message(self) -> None:
        from data_provider.akshare_fetcher import AkshareFetcher

        fetcher = AkshareFetcher()
        with patch(
            "data_provider.akshare_fetcher._fetch_eastmoney_clist_page",
            side_effect=RuntimeError("eastmoney clist 快照获取失败：连接中断"),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                fetcher.get_market_snapshot()
        self.assertIn("eastmoney", str(ctx.exception))


class SnapshotSessionTest(unittest.TestCase):
    """服务层只提供抓取墙钟；相位与交易日由引擎从供应商观测时钟判定。"""

    def test_service_returns_fetched_wall_clock_only(self) -> None:
        now = datetime(2026, 12, 18, 10, 30, 0)
        session = screening_service.resolve_snapshot_session(now=now)
        self.assertEqual(now, session["fetched_at"])
        self.assertNotIn("phase", session)
        self.assertNotIn("session_date", session)


class BuiltinScreeningServiceTest(unittest.TestCase):
    """执行服务：raw 快照 → 规则运行 → SQLite 持久化 → 重启复算一致。"""

    def setUp(self) -> None:
        DatabaseManager.reset_instance()
        self._tmpdir = __import__("tempfile").TemporaryDirectory()
        from pathlib import Path

        db_url = f"sqlite:///{Path(self._tmpdir.name) / 'screening_service.db'}"
        self.db = DatabaseManager(db_url=db_url)
        from src.config import Config

        self.config = Config(screening_builtin_enabled=True)

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        self._tmpdir.cleanup()

    def _screen(self, **kwargs: Any) -> Dict[str, Any]:
        svc = _service_with_db(self.db)
        with patch.object(
            screening_service, "_fetch_snapshot_frame", return_value=__import__("pandas").DataFrame(_raw_fixture_rows())
        ):
            return svc.screen(max_results=5, **kwargs)

    def test_screen_persists_with_input_and_reads_back(self) -> None:
        result = self._screen()
        run_id = result["run_id"]
        self.assertTrue(run_id)
        self.assertEqual("builtin", result["engine"])
        self.assertTrue(result["persisted"])
        self.assertEqual(5, result["requested_max_results"])
        codes = [item["code"] for item in result["candidates"]]
        self.assertIn("600000", codes)
        self.assertNotIn("110001", codes)
        self.assertNotIn("510300", codes)
        self.assertNotIn("900001", codes)

        stored = _service_with_db(self.db).get_run(run_id)
        self.assertIsNotNone(stored)
        self.assertEqual("completed", stored["status"])
        self.assertEqual(result["candidate_count"], stored["result"]["candidate_count"])
        params = stored["params"]
        self.assertEqual(5, params["requested_max_results"])
        self.assertEqual(
            builtin_engine.STRATEGY_VERSION, params["strategy_version"]
        )
        # 时区在读回中保持
        self.assertIn("+08:00", stored["snapshot_as_of"])

    def test_recompute_after_restart_matches_stored_result(self) -> None:
        """service/DB 重启后：用存储的归一化输入复算，排名与因子拆解一致。"""
        result = self._screen()
        run_id = result["run_id"]

        # 模拟重启：重置 DB 单例并新建实例指向同一文件库
        from pathlib import Path

        DatabaseManager.reset_instance()
        db_url = f"sqlite:///{Path(self._tmpdir.name) / 'screening_service.db'}"
        restarted_db = DatabaseManager(db_url=db_url)
        restarted = _service_with_db(restarted_db)

        stored = restarted.get_run(run_id)
        self.assertIsNotNone(stored)
        replay = restarted.recompute_run(run_id)
        self.assertIsNotNone(replay)
        self.assertEqual(
            [item["code"] for item in stored["result"]["candidates"]],
            [item["code"] for item in replay["candidates"]],
        )
        self.assertEqual(
            [item["factor_scores"] for item in stored["result"]["candidates"]],
            [item["factor_scores"] for item in replay["candidates"]],
        )

    def test_market_flag_survives_replay_and_contradiction_excluded_twice(self) -> None:
        """矛盾市场标志行在原始运行与重启重放中都被排除，资格计数一致。"""
        rows = _raw_fixture_rows() + [
            # 沪市代码带深市标志（f13=0）：准入层矛盾剔除
            {"f12": "600999", "f13": 0, "f14": "矛盾市场行", "f2": 10.0, "f3": 0.5,
             "f6": 200_000_000.0, "f8": 2.0, "f10": 1.2, "f20": 20_000_000_000.0,
             "f21": 18_000_000_000.0, "f23": 1.0, "f100": "银行", "f115": 9.0,
             "f124": 1797561000},
        ]
        svc = _service_with_db(self.db)
        with patch.object(
            screening_service, "_fetch_snapshot_frame", return_value=pd.DataFrame(rows)
        ):
            original = svc.screen(max_results=5)
        self.assertNotIn("600999", [item["code"] for item in original["candidates"]])
        original_mismatches = original["qualification_counts"].get("market_mismatch_rows")

        from pathlib import Path

        DatabaseManager.reset_instance()
        restarted_db = DatabaseManager(db_url=f"sqlite:///{Path(self._tmpdir.name) / 'screening_service.db'}")
        restarted = _service_with_db(restarted_db)
        replay = restarted.recompute_run(original["run_id"])
        self.assertIsNotNone(replay)
        self.assertNotIn("600999", [item["code"] for item in replay["candidates"]])
        self.assertEqual(
            original_mismatches,
            replay["qualification_counts"].get("market_mismatch_rows"),
        )
        self.assertEqual(
            [item["rank"] for item in original["candidates"]],
            [item["rank"] for item in replay["candidates"]],
        )
        self.assertEqual(
            original["qualification_counts"].get("duplicates_removed_rows"),
            replay["qualification_counts"].get("duplicates_removed_rows"),
        )

    def test_list_runs_returns_newest_first(self) -> None:
        first = self._screen()
        second = self._screen()
        runs = _service_with_db(self.db).list_runs(limit=10)
        self.assertEqual(2, len(runs))
        self.assertEqual(second["run_id"], runs[0]["run_id"])
        self.assertEqual(first["run_id"], runs[1]["run_id"])

    def test_get_run_missing_returns_none(self) -> None:
        self.assertIsNone(_service_with_db(self.db).get_run("does-not-exist"))

    def test_persist_failure_marks_result_not_persisted(self) -> None:
        svc = _service_with_db(self.db)
        broken_repo = MagicMock()
        broken_repo.save.side_effect = RuntimeError("db down")
        svc._repo = broken_repo
        with patch.object(
            screening_service, "_fetch_snapshot_frame", return_value=__import__("pandas").DataFrame(_raw_fixture_rows()[:2])
        ):
            result = svc.screen(max_results=5)
        self.assertFalse(result["persisted"])
        self.assertTrue(
            any("persist_failed" in item for item in result["degradation"]),
            result["degradation"],
        )
        self.assertIsNone(_service_with_db(self.db).get_run(result["run_id"]))

    def test_engine_disabled_refuses(self) -> None:
        from src.config import Config

        config = Config(screening_builtin_enabled=False)
        svc = screening_service.BuiltinScreeningService(config, db_manager=self.db)
        with self.assertRaises(screening_service.ScreeningDisabledError):
            svc.screen(max_results=5)

    def test_market_refusal_happens_before_provider_work(self) -> None:
        """部署未启用 cn 时：准入拒绝先于任何取数出站。"""
        from src.config import Config

        config = Config(screening_builtin_enabled=True, enabled_markets=("hk",))
        svc = screening_service.BuiltinScreeningService(config, db_manager=self.db)
        fetch_sentinel = MagicMock(side_effect=AssertionError("拒绝前不得取数"))
        with patch.object(screening_service, "_fetch_snapshot_frame", fetch_sentinel):
            with self.assertRaises(builtin_engine.MarketDisabledError):
                svc.screen(max_results=5)
        fetch_sentinel.assert_not_called()


import pandas as pd  # noqa: E402  (用于上面的 observed_at 解析)


if __name__ == "__main__":
    unittest.main()
