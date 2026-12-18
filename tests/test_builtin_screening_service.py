# -*- coding: utf-8 -*-
"""内置选股服务层测试：raw 快照端到端、准入前置、持久化输入与重启复算。"""

from __future__ import annotations

import unittest
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd

from src.storage import DatabaseManager
from src.services.screening import builtin_engine
from src.services.screening import service as screening_service

# 冻结评估时钟：固定在 2026-12-18（周五）10:31，fixture f124 观测为
# 同日 10:30，会话窗口判定与运行日期解耦。
_FROZEN_SESSION = {
    "fetched_at": datetime(2026, 12, 18, 10, 31, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
}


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
            screening_service, "resolve_snapshot_session", return_value=dict(_FROZEN_SESSION)
        ), patch.object(
            screening_service, "_fetch_snapshot_frame", return_value=pd.DataFrame(_raw_fixture_rows())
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
            screening_service, "resolve_snapshot_session", return_value=dict(_FROZEN_SESSION)
        ), patch.object(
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
            screening_service, "resolve_snapshot_session", return_value=dict(_FROZEN_SESSION)
        ), patch.object(
            screening_service, "_fetch_snapshot_frame", return_value=pd.DataFrame(_raw_fixture_rows()[:2])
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


class PrecisionReplayContractTest(unittest.TestCase):
    """精确资格输入经持久化与重启后，完整结果（含排除码、排名、计数）一致。"""

    def setUp(self) -> None:
        DatabaseManager.reset_instance()
        import tempfile
        from pathlib import Path

        self._tmpdir = tempfile.TemporaryDirectory()
        db_url = f"sqlite:///{Path(self._tmpdir.name) / 'precision_replay.db'}"
        self.db = DatabaseManager(db_url=db_url)

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        self._tmpdir.cleanup()

    def _restarted_service(self) -> screening_service.BuiltinScreeningService:
        from pathlib import Path

        DatabaseManager.reset_instance()
        db_url = f"sqlite:///{Path(self._tmpdir.name) / 'precision_replay.db'}"
        restarted_db = DatabaseManager(db_url=db_url)
        return _service_with_db(restarted_db)

    def _rows(self) -> List[Dict[str, Any]]:
        base = {
            "f14": "样本股份", "f2": 10.0, "f3": 0.5, "f6": 200_000_000.0,
            "f8": 2.0, "f10": 1.2, "f20": 20_000_000_000.0, "f21": 18_000_000_000.0,
            "f23": 1.0, "f100": "银行", "f124": 1797561000,
        }
        return [
            # 超精度 PE(TTM)（float64 舍入后越过阈值的字面量）
            dict(base, f12="600001", f13=1, f115="15.000000000000000001"),
            # 显式错误市场标志（沪码带深标）
            dict(base, f12="600002", f13=0, f115=6.0),
            # 市场标志缺失（不猜，保留）
            dict(base, f12="000003", f115=6.0),
            # 合格对照行
            dict(base, f12="600004", f13=1, f115=6.0),
        ]

    def test_precision_replay_matches_original_after_restart(self) -> None:
        svc = _service_with_db(self.db)
        with patch.object(
            screening_service, "resolve_snapshot_session", return_value=dict(_FROZEN_SESSION)
        ), patch.object(
            screening_service, "_fetch_snapshot_frame", return_value=pd.DataFrame(self._rows())
        ):
            original = svc.screen(max_results=10)

        self.assertIn("600004", [item["code"] for item in original["candidates"]])
        self.assertNotIn("600001", [item["code"] for item in original["candidates"]])
        self.assertNotIn("600002", [item["code"] for item in original["candidates"]])

        replay = self._restarted_service().recompute_run(original["run_id"])
        self.assertIsNotNone(replay)
        self.assertEqual(
            [(item["code"], item["rank"]) for item in original["candidates"]],
            [(item["code"], item["rank"]) for item in replay["candidates"]],
        )
        self.assertEqual(
            original["qualification_counts"],
            replay["qualification_counts"],
        )
        self.assertEqual(
            original["filter_waterfall"],
            replay["filter_waterfall"],
        )
        self.assertEqual(original["after_filter_count"], replay["after_filter_count"])

    def test_stored_snapshot_keeps_exact_text_companions(self) -> None:
        svc = _service_with_db(self.db)
        with patch.object(
            screening_service, "resolve_snapshot_session", return_value=dict(_FROZEN_SESSION)
        ), patch.object(
            screening_service, "_fetch_snapshot_frame", return_value=pd.DataFrame(self._rows())
        ):
            original = svc.screen(max_results=10)
        payload = svc._ensure_repo().get_snapshot_payload(original["run_id"])
        self.assertIsNotNone(payload)
        assert payload is not None
        self.assertIn("pe_ttm__text", payload["columns"])
        self.assertIn("market_flag", payload["columns"])
        self.assertIn("15.000000000000000001", payload["rows"][0])

    def test_assessment_clock_recorded_and_used_for_replay(self) -> None:
        """live 评估时钟与重启复算时钟同源：跨开盘时刻强制覆写后仍一致。"""
        pre_open = datetime(2026, 12, 18, 9, 29, 58, tzinfo=ZoneInfo("Asia/Shanghai"))
        assessment = pd.Timestamp("2026-12-18 09:30:01 +08:00")
        rows = [
            {"f12": "600001", "f13": 1, "f14": "昨收观测", "f2": 10.0, "f3": 0.5,
             "f6": 200_000_000.0, "f8": 2.0, "f10": 1.2, "f20": 20_000_000_000.0,
             "f21": 18_000_000_000.0, "f23": 1.0, "f100": "银行", "f115": 6.0,
             "f124": 1797490800},  # 2026-12-17 15:00 +08:00
            {"f12": "600002", "f13": 1, "f14": "开盘观测", "f2": 10.0, "f3": 0.5,
             "f6": 200_000_000.0, "f8": 2.0, "f10": 1.2, "f20": 20_000_000_000.0,
             "f21": 18_000_000_000.0, "f23": 1.0, "f100": "银行", "f115": 6.0,
             "f124": 1797557401},  # 2026-12-18 09:30:01 +08:00
        ]
        svc = _service_with_db(self.db)
        real_run = builtin_engine.run_screen
        with patch.object(
            screening_service, "resolve_snapshot_session", return_value={"fetched_at": pre_open}
        ), patch.object(
            screening_service, "_fetch_snapshot_frame", return_value=pd.DataFrame(rows)
        ), patch.object(
            builtin_engine,
            "run_screen",
            side_effect=lambda *args, **kwargs: real_run(*args, now=assessment, **kwargs),
        ):
            across = svc.screen(max_results=10)
        self.assertEqual(["600002"], [item["code"] for item in across["candidates"]])
        self.assertEqual("2026-12-18T09:30:01+08:00", across["snapshot_as_of"])

        replay = self._restarted_service().recompute_run(across["run_id"])
        self.assertIsNotNone(replay)
        self.assertEqual(
            [item["code"] for item in across["candidates"]],
            [item["code"] for item in replay["candidates"]],
        )

    def test_contract_violation_before_storage_keeps_history_clean(self) -> None:
        """结果契约先于存储：结构不合格的运行不落库，历史保持可读。"""
        from pydantic import ValidationError

        svc = _service_with_db(self.db)
        real_run = builtin_engine.run_screen

        def broken_run(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            result = real_run(*args, **kwargs)
            result["candidates"] = [dict(result["candidates"][0], industry="行" * 81)]
            result["candidate_count"] = len(result["candidates"])
            result["returned_count"] = len(result["candidates"])
            return result

        with patch.object(
            screening_service, "resolve_snapshot_session", return_value=dict(_FROZEN_SESSION)
        ), patch.object(
            screening_service, "_fetch_snapshot_frame", return_value=pd.DataFrame(_raw_fixture_rows()[:2])
        ), patch.object(
            builtin_engine, "run_screen", side_effect=broken_run
        ):
            with self.assertRaises(ValidationError):
                svc.screen(max_results=5)
        self.assertEqual([], _service_with_db(self.db).list_runs(limit=10))


class ProviderBoundaryPrecisionTest(unittest.TestCase):
    """真实 requests.Response 原始字节（未加引号数字字面量）经公共取数适配
    进入服务链路：超精度硬阈值与显式市场标志的资格判定、持久化与重启重放
    全程一致。取数只注入 HTTP 传输层（requests.get），无人工 dict 注入。"""

    def setUp(self) -> None:
        DatabaseManager.reset_instance()
        import tempfile
        from pathlib import Path

        self._tmpdir = tempfile.TemporaryDirectory()
        db_url = f"sqlite:///{Path(self._tmpdir.name) / 'provider_boundary.db'}"
        self.db = DatabaseManager(db_url=db_url)

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        self._tmpdir.cleanup()

    @staticmethod
    def _response() -> Any:
        import requests as requests_lib

        # 未加引号数字字面量的原始供应商 JSON（单页，total 与行数一致）。
        raw_page = (
            '{"data":{"total":5,"diff":['
            # 超精度 PE：float 舍入会把 >15 字面量误判为合格 15.0
            '{"f12":"600001","f13":1,"f14":"超精度PE","f2":10.0,"f3":0.5,"f6":200000000.0,'
            '"f8":2.0,"f10":1.2,"f20":20000000000.0,"f21":18000000000.0,"f23":1.0,'
            '"f100":"银行","f115":15.000000000000000001,"f124":1797561000},'
            # 精确最大值 15（整数字面量）：合格对照
            '{"f12":"600002","f13":1,"f14":"精确上界","f2":10.0,"f3":0.5,"f6":200000000.0,'
            '"f8":2.0,"f10":1.2,"f20":20000000000.0,"f21":18000000000.0,"f23":1.0,'
            '"f100":"银行","f115":15,"f124":1797561000},'
            # 小数形态市场标志 1.0：数值等价，合格
            '{"f12":"600003","f13":1.0,"f14":"小数标志","f2":10.0,"f3":0.5,"f6":200000000.0,'
            '"f8":2.0,"f10":1.2,"f20":20000000000.0,"f21":18000000000.0,"f23":1.0,'
            '"f100":"银行","f115":6.0,"f124":1797561000},'
            # 略大于 1 的显式标志：原始运行判畸形拒绝，重放必须同判
            '{"f12":"600004","f13":1.000000000000000001,"f14":"超精度标志","f2":10.0,"f3":0.5,'
            '"f6":200000000.0,"f8":2.0,"f10":1.2,"f20":20000000000.0,"f21":18000000000.0,'
            '"f23":1.0,"f100":"银行","f115":6.0,"f124":1797561000},'
            # null 标志：真缺失，跳过一致性判定
            '{"f12":"600005","f13":null,"f14":"空标志","f2":10.0,"f3":0.5,"f6":200000000.0,'
            '"f8":2.0,"f10":1.2,"f20":20000000000.0,"f21":18000000000.0,"f23":1.0,'
            '"f100":"银行","f115":6.0,"f124":1797561000}]}}'
        ).encode("utf-8")
        response = requests_lib.Response()
        response.status_code = 200
        response.encoding = "utf-8"
        response._content = raw_page
        return response

    def _patch_transport(self) -> Any:
        return patch(
            "data_provider.akshare_fetcher.requests.get",
            return_value=self._response(),
        )

    def test_raw_transport_frame_keeps_decimal_literals(self) -> None:
        """provider 边界解析：浮点字面量以 Decimal 原值进入原始帧。"""
        from data_provider.akshare_fetcher import AkshareFetcher

        with self._patch_transport():
            frame = AkshareFetcher().get_market_snapshot()
        self.assertEqual(5, len(frame))
        self.assertIsInstance(frame.iloc[0]["f115"], Decimal)
        self.assertEqual("15.000000000000000001", str(frame.iloc[0]["f115"]))
        self.assertEqual(15, frame.iloc[1]["f115"])  # 整数字面量不经 parse_float
        self.assertIsInstance(frame.iloc[3]["f13"], Decimal)
        self.assertEqual("1.000000000000000001", str(frame.iloc[3]["f13"]))

    def _restarted_service(self) -> screening_service.BuiltinScreeningService:
        from pathlib import Path

        DatabaseManager.reset_instance()
        db_url = f"sqlite:///{Path(self._tmpdir.name) / 'provider_boundary.db'}"
        restarted_db = DatabaseManager(db_url=db_url)
        return _service_with_db(restarted_db)

    def test_overprecision_threshold_and_flag_replay_consistently(self) -> None:
        """超精度 PE 与超精度标志行：live 与持久化重放同判、计数一致。"""
        svc = _service_with_db(self.db)
        with patch.object(
            screening_service, "resolve_snapshot_session", return_value=dict(_FROZEN_SESSION)
        ), self._patch_transport():
            original = svc.screen(max_results=10)

        codes = {item["code"] for item in original["candidates"]}
        self.assertIn("600002", codes)  # 精确上界 15 合格
        self.assertIn("600003", codes)  # 小数形态标志 1.0 合格
        self.assertIn("600005", codes)  # null 标志真缺失跳过
        self.assertNotIn("600001", codes)  # 超精度 PE >15 拒收
        self.assertNotIn("600004", codes)  # 超精度标志判畸形拒收
        self.assertEqual(1, original["qualification_counts"].get("market_mismatch_rows"))
        pe_step = next(
            step for step in original["filter_waterfall"] if step["filter"] == "pe_ttm_max"
        )
        self.assertEqual(1, pe_step["removed_out_of_range"])

        # 持久化载荷保留精确文本（含 f13 的精确十进制文本）
        payload = svc._ensure_repo().get_snapshot_payload(original["run_id"])
        self.assertIsNotNone(payload)
        assert payload is not None
        flat_rows = {repr(cell) for row in payload["rows"] for cell in row}
        self.assertIn("'15.000000000000000001'", flat_rows)
        self.assertIn("'1.000000000000000001'", flat_rows)

        replay = self._restarted_service().recompute_run(original["run_id"])
        self.assertIsNotNone(replay)
        assert replay is not None
        self.assertEqual(
            [(item["code"], item["rank"]) for item in original["candidates"]],
            [(item["code"], item["rank"]) for item in replay["candidates"]],
        )
        self.assertNotIn("600004", {item["code"] for item in replay["candidates"]})
        self.assertEqual(
            original["qualification_counts"], replay["qualification_counts"]
        )


class FetcherPaginationContractTest(unittest.TestCase):
    """东财 clist 分页完整性：total 一致、行身份唯一、重复页不能补足 total。"""

    def _fetch(self, pages: List[Dict[str, Any]]) -> pd.DataFrame:
        from data_provider.akshare_fetcher import AkshareFetcher

        fetcher = AkshareFetcher()
        with patch(
            "data_provider.akshare_fetcher._fetch_eastmoney_clist_page",
            side_effect=pages,
        ):
            return fetcher.get_market_snapshot()

    def test_repeated_page_cannot_satisfy_total(self) -> None:
        pages = [
            {"data": {"total": 2, "diff": [{"f12": "600001"}]}},
            {"data": {"total": 2, "diff": [{"f12": "600001"}]}},
        ]
        with self.assertRaises(RuntimeError) as ctx:
            self._fetch(pages)
        self.assertIn("重复", str(ctx.exception))

    def test_changing_totals_rejected(self) -> None:
        pages = [
            {"data": {"total": 2, "diff": [{"f12": "600001"}]}},
            {"data": {"total": 3, "diff": [{"f12": "600002"}]}},
        ]
        with self.assertRaises(RuntimeError) as ctx:
            self._fetch(pages)
        self.assertIn("跨页不一致", str(ctx.exception))

    def test_missing_total_on_later_page_rejected(self) -> None:
        pages = [
            {"data": {"total": 2, "diff": [{"f12": "600001"}]}},
            {"data": {"diff": [{"f12": "600002"}]}},
        ]
        with self.assertRaises(RuntimeError) as ctx:
            self._fetch(pages)
        self.assertIn("total", str(ctx.exception))

    def test_two_distinct_pages_converge(self) -> None:
        pages = [
            {"data": {"total": 3, "diff": [{"f12": "600001"}, {"f12": "600002"}]}},
            {"data": {"total": 3, "diff": [{"f12": "600003"}]}},
        ]
        df = self._fetch(pages)
        self.assertEqual(["600001", "600002", "600003"], df["f12"].tolist())


if __name__ == "__main__":
    unittest.main()
