# -*- coding: utf-8 -*-
"""Issue #176：报告身份稳定、上海归档日与首页快照分页。

三个验收面共用真实 SQLite 与公开历史 API：

1. 身份稳定：删除最高主键后新报告不复用旧号（新装库、升级库、并发写），
   旧数字链接保持 404，既有有效链接不受影响，删除仍照常清理回测与决策信号；
2. 上海归档：新记录保存可确认时区的时刻（created_at_utc）与上海报告日
   （report_day），同一 UTC 瞬时在不同宿主时区归入同一上海日；旧 naive
   记录两列为 NULL，按原 naive 日期参与日筛且不按迁移主机改天；
3. 快照分页：首页列表 watermark+cursor 在并发写入/删除间不重复不漏读，
   过期与筛选不匹配显式失效，畸形 cursor 明确报错，旧偏移分页调用方不变。
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Barrier
from typing import List

try:
    from fastapi.testclient import TestClient
    from api.app import create_app
except ModuleNotFoundError:  # pragma: no cover - 环境缺 FastAPI 时仅影响 API 用例
    TestClient = None  # type: ignore[assignment,misc]
    create_app = None  # type: ignore[assignment]

from src.analyzer import AnalysisResult
from src.config import Config
from src.storage import AnalysisHistory, DatabaseManager

import src.auth as auth


def _save_report(
    db: DatabaseManager,
    *,
    code: str,
    name: str,
    query_id: str,
) -> int:
    saved = db.save_analysis_history(
        result=AnalysisResult(
            code=code,
            name=name,
            sentiment_score=62,
            trend_prediction="震荡",
            operation_advice="持有",
            analysis_summary="身份稳定验收记录",
        ),
        query_id=query_id,
        report_type="simple",
        news_content=None,
        context_snapshot=None,
        save_snapshot=False,
    )
    assert saved > 0
    return saved


class StableReportIdentityTestCase(unittest.TestCase):
    """删除最高主键后，报告 ID 不得复用；旧链接保持不可用。"""

    def setUp(self) -> None:
        auth._auth_enabled = False
        self._temp_dir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._temp_dir.name, "identity.db")
        os.environ["DATABASE_PATH"] = self._db_path
        Config._instance = None
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()

    def tearDown(self) -> None:
        DatabaseManager.reset_instance()
        self._temp_dir.cleanup()

    def _save(self, code: str, name: str, query_id: str) -> int:
        return _save_report(self.db, code=code, name=name, query_id=query_id)

    def test_deleted_highest_id_never_reused_on_fresh_db(self) -> None:
        """新装库：删除最高 ID 后新报告拿到全新身份，旧号保持不存在。"""
        survivor = self._save("600519", "贵州茅台", "identity-survivor")
        removed = self._save("000001", "平安银行", "identity-removed")
        self.assertGreater(removed, survivor)

        deleted = self.db.delete_analysis_history_records([removed])
        self.assertEqual(deleted, 1)
        self.assertIsNone(self.db.get_analysis_history_by_id(removed))

        fresh = self._save("600031", "三一重工", "identity-after-delete")
        self.assertGreater(fresh, removed, "新报告不得复用已删除的最高 ID")
        self.assertIsNone(self.db.get_analysis_history_by_id(removed))
        survivor_row = self.db.get_analysis_history_by_id(survivor)
        self.assertIsNotNone(survivor_row)
        assert survivor_row is not None
        self.assertEqual(survivor_row.query_id, "identity-survivor")

    def test_deleted_highest_id_never_reused_on_upgraded_legacy_db(self) -> None:
        """升级库：旧 DDL（无新增列、无高水位表）初始化后同样不复用 ID。"""
        self.db = None  # 关闭新装库实例，改用手工构造的旧库
        DatabaseManager.reset_instance()

        legacy_path = os.path.join(self._temp_dir.name, "legacy.db")
        conn = sqlite3.connect(legacy_path)
        try:
            conn.execute(
                "CREATE TABLE analysis_history ("
                "id INTEGER NOT NULL PRIMARY KEY, "
                "query_id VARCHAR(64), "
                "code VARCHAR(10) NOT NULL, "
                "name VARCHAR(50), "
                "report_type VARCHAR(16), "
                "sentiment_score INTEGER, "
                "operation_advice VARCHAR(20), "
                "trend_prediction VARCHAR(50), "
                "analysis_summary TEXT, "
                "raw_result TEXT, "
                "news_content TEXT, "
                "context_snapshot TEXT, "
                "run_metadata TEXT, "
                "ideal_buy FLOAT, secondary_buy FLOAT, "
                "stop_loss FLOAT, take_profit FLOAT, "
                "research_framework TEXT, bayesian_framework TEXT, "
                "supply_chain TEXT, value_scenarios TEXT, "
                "investment_conclusion TEXT, "
                "created_at DATETIME NOT NULL)"
            )
            conn.execute(
                "CREATE INDEX ix_analysis_history_code ON analysis_history (code)"
            )
            conn.execute(
                "CREATE INDEX ix_analysis_history_created_at "
                "ON analysis_history (created_at)"
            )
            for row_id, query in ((1, "legacy-a"), (2, "legacy-b"), (3, "legacy-c")):
                conn.execute(
                    "INSERT INTO analysis_history "
                    "(id, query_id, code, report_type, created_at) "
                    "VALUES (?, ?, '600519', 'simple', '2026-12-01 10:00:00')",
                    (row_id, query),
                )
            conn.commit()
        finally:
            conn.close()

        os.environ["DATABASE_PATH"] = legacy_path
        Config._instance = None
        self.db = DatabaseManager.get_instance()

        # 初始化必须补齐新增列：缺列时 ORM 全列 SELECT 与写入都会失败。
        with self.db.get_session() as session:
            row = session.get(AnalysisHistory, 2)
            self.assertIsNotNone(row)

        deleted = self.db.delete_analysis_history_records([3])
        self.assertEqual(deleted, 1)
        fresh = self._save("600031", "三一重工", "legacy-after-delete")
        self.assertGreater(fresh, 3, "升级库同样不得复用已删除的最高 ID")
        self.assertIsNone(self.db.get_analysis_history_by_id(3))
        with self.db.get_session() as session:
            kept = session.get(AnalysisHistory, 1)
            self.assertIsNotNone(kept)
            assert kept is not None
            self.assertEqual(kept.query_id, "legacy-a")

    def test_concurrent_writers_get_distinct_ids_after_highest_delete(self) -> None:
        """并发写：删除最高 ID 后多线程同时保存，ID 互异且不复用旧号。"""
        survivor = self._save("600519", "贵州茅台", "concurrent-survivor")
        removed = self._save("000001", "平安银行", "concurrent-removed")
        self.db.delete_analysis_history_records([removed])

        db = self.db
        ready = Barrier(4)
        labels = [f"parallel-{i}" for i in range(4)]

        def write(label: str) -> int:
            ready.wait(timeout=8)
            return _save_report(
                db, code="600031", name="三一重工", query_id=label
            )

        with ThreadPoolExecutor(max_workers=len(labels)) as pool:
            ids: List[int] = list(pool.map(write, labels))

        self.assertEqual(len(set(ids)), len(ids), "并发写入必须拿到互异 ID")
        self.assertGreater(min(ids), removed, "任何并发写入都不得复用旧号")

        # 重开数据库后再核对：高水位持久化，链接身份跨进程稳定。
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        self.assertIsNone(self.db.get_analysis_history_by_id(removed))
        survivor_row = self.db.get_analysis_history_by_id(survivor)
        self.assertIsNotNone(survivor_row)
        for record_id in ids:
            row = self.db.get_analysis_history_by_id(record_id)
            self.assertIsNotNone(row)
            assert row is not None
            self.assertIn(row.query_id, labels)

    def test_delete_highest_id_still_cleans_backtests_and_signals(self) -> None:
        """删除最高 ID 的既有清理契约（回测/决策信号）不得被身份机制破坏。"""
        from src.storage import BacktestResult, DecisionSignalRecord

        removed = self._save("000001", "平安银行", "cleanup-removed")
        with self.db.get_session() as session:
            session.add(
                BacktestResult(
                    analysis_history_id=removed,
                    code="000001",
                )
            )
            session.add(
                DecisionSignalRecord(
                    stock_code="000001",
                    market="cn",
                    source_type="analysis",
                    source_report_id=removed,
                    trigger_source="identity_cleanup",
                    action="hold",
                )
            )
            session.commit()

        self.assertEqual(
            self.db.delete_analysis_history_records([removed]), 1
        )
        with self.db.get_session() as session:
            self.assertEqual(
                session.query(BacktestResult)
                .filter(BacktestResult.analysis_history_id == removed)
                .count(),
                0,
            )
            self.assertEqual(
                session.query(DecisionSignalRecord)
                .filter(
                    DecisionSignalRecord.source_type == "analysis",
                    DecisionSignalRecord.source_report_id == removed,
                )
                .count(),
                0,
            )


@unittest.skipIf(TestClient is None, "FastAPI TestClient 不可用")
class CrossHostOrderAndLegacyCursorTestCase(unittest.TestCase):
    """R1 P1/P2：已知时刻跨宿主同刻排序；旧秒精度文本游标到末页。"""

    def setUp(self) -> None:
        assert TestClient is not None and create_app is not None
        auth._auth_enabled = False
        self._temp_dir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._temp_dir.name, "r1-storage.db")
        os.environ["DATABASE_PATH"] = self._db_path
        Config._instance = None
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        static_dir = Path(self._temp_dir.name) / "empty-static"
        static_dir.mkdir(exist_ok=True)
        self.client = TestClient(create_app(static_dir=static_dir))

    def tearDown(self) -> None:
        if hasattr(self.client, "close"):
            self.client.close()
        DatabaseManager.reset_instance()
        self._temp_dir.cleanup()

    def _save_at(self, iso_instant: str, host_tz: str, query_id: str) -> int:
        import time as time_module
        from datetime import datetime
        from unittest.mock import patch

        instant = datetime.fromisoformat(iso_instant)
        os.environ["TZ"] = host_tz
        if hasattr(time_module, "tzset"):
            time_module.tzset()

        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):  # type: ignore[override]
                zoned = instant.astimezone(tz)
                return zoned if tz is not None else zoned.replace(tzinfo=None)

        try:
            with patch("src.storage.datetime", FrozenDateTime):
                return _save_report(
                    self.db, code="600519", name="贵州茅台", query_id=query_id
                )
        finally:
            self._restore_tz()

    def _restore_tz(self) -> None:
        import time as time_module

        os.environ.pop("TZ", None)
        if hasattr(time_module, "tzset"):
            time_module.tzset()

    def test_same_instant_across_writer_hosts_orders_by_known_time(self) -> None:
        """同一 UTC 瞬时经 上海/洛杉矶 双宿主写入：同刻并列按稳定身份排序。

        naive created_at（宿主墙钟）不得作为跨宿主排序键；已知时刻以
        created_at_utc 归一键排序，同键并列 id 决胜。
        """
        first = self._save_at(
            "2026-12-16T16:00:00+00:00", "Asia/Shanghai", "r1-shanghai"
        )
        second = self._save_at(
            "2026-12-16T16:00:00+00:00", "America/Los_Angeles", "r1-la"
        )
        self.assertEqual(first, 1)
        self.assertEqual(second, 2)

        payload = self.client.get(
            "/api/v1/history", params={"normal_only": "true"}
        ).json()
        self.assertEqual(
            [item["id"] for item in payload["items"]],
            [second, first],
            "已知时刻排序必须与写入宿主无关，同刻按 id 决胜",
        )

    def test_legacy_second_resolution_cursor_reaches_final_page(self) -> None:
        """升级库旧秒精度文本：游标推进到末页，不重复不消失。

        排序键、游标投影与比较必须共用同一 SQL 口径；Python datetime
        绑定补微秒不得改变比较结果。
        """
        conn = sqlite3.connect(self._db_path)
        try:
            # 旧 DDL 时代的文本表示：秒精度（无小数位）。
            for row_id in (10, 11, 12):
                conn.execute(
                    "INSERT INTO analysis_history "
                    "(id, query_id, code, report_type, created_at) "
                    "VALUES (?, 'legacy-seconds', '600519', 'simple', "
                    "'2026-12-01 10:00:00')",
                    (row_id,),
                )
            # 混合精度：同秒带微秒与不同秒，不得重复或消失。
            conn.execute(
                "INSERT INTO analysis_history "
                "(id, query_id, code, report_type, created_at) "
                "VALUES (13, 'legacy-mixed', '600519', 'simple', "
                "'2026-12-01 10:00:00.000000')"
            )
            conn.execute(
                "INSERT INTO analysis_history "
                "(id, query_id, code, report_type, created_at) "
                "VALUES (14, 'legacy-mixed-2', '600519', 'simple', "
                "'2026-11-30 09:30:15')"
            )
            conn.commit()
        finally:
            conn.close()

        seen: List[int] = []
        cursor = None
        for _ in range(10):  # 有界推进，防回归成死循环
            params = {"normal_only": "true", "report_day": "2026-12-01", "limit": 1}
            if cursor:
                params["cursor"] = cursor
            payload = self.client.get("/api/v1/history", params=params).json()
            seen.extend(item["id"] for item in payload["items"])
            cursor = payload["next_cursor"]
            if not cursor:
                break
        self.assertEqual(seen, [13, 12, 11, 10], "同秒并列 id 决胜且逐页推进到末页")
        self.assertIsNone(cursor)

    def test_invalid_new_boundary_dates_return_422(self) -> None:
        """report_day 走 Pydantic 严格 date 校验 → 422；旧 start/end 宽松不变。"""
        self._save_at("2026-12-15T10:00:00+00:00", "Asia/Shanghai", "r1-day")
        for bad_day in ("2026-1-2", "", "2026-13-01", "not-a-date", "1797465600"):
            response = self.client.get(
                "/api/v1/history", params={"report_day": bad_day}
            )
            self.assertEqual(
                response.status_code, 422, f"report_day={bad_day!r} 应 422"
            )
        legacy = self.client.get(
            "/api/v1/history", params={"start_date": "2026-1-2"}
        )
        self.assertEqual(legacy.status_code, 200, "旧 start_date 宽松契约不变")

    def test_snapshot_fields_scoped_to_normal_only(self) -> None:
        """快照字段只属于 normal_only（首页）路径；旧偏移调用方为 null。"""
        self._save_at("2026-12-15T10:00:00+00:00", "Asia/Shanghai", "r1-scope")
        legacy = self.client.get("/api/v1/history", params={"page": 1, "limit": 5}).json()
        self.assertIsNone(legacy["watermark"])
        self.assertIsNone(legacy["next_cursor"])
        home = self.client.get(
            "/api/v1/history", params={"normal_only": "true", "limit": 5}
        ).json()
        self.assertIsNotNone(home["watermark"])

    def test_home_failure_is_not_masqueraded_as_empty(self) -> None:
        """首页路径存储读失败必须 500、不伪装空列表，且 500 体不含内部诊断。"""
        self._save_at("2026-12-15T10:00:00+00:00", "Asia/Shanghai", "r1-fail")
        from unittest.mock import patch

        synthetic = "SECRET-SQLITE analysis_history SELECT max_id bind simple"
        with patch.object(
            self.db,
            "get_analysis_history_paginated",
            side_effect=RuntimeError(synthetic),
        ):
            failed = self.client.get(
                "/api/v1/history", params={"normal_only": "true"}
            )
            self.assertEqual(failed.status_code, 500)
            # R2：公共错误体为固定中性文案，不外发 SQLite 异常串/SQL/绑定参数。
            self.assertNotIn(synthetic, failed.text)
            self.assertNotIn("analysis_history", failed.text)
            self.assertNotIn("SELECT", failed.text)
        # 存储恢复后同路径正常返回（真实空列表仍可见）。
        ok = self.client.get("/api/v1/history", params={"normal_only": "true"})
        self.assertEqual(ok.status_code, 200)

    def test_mixed_precision_known_and_legacy_boundary_walk(self) -> None:
        """同秒异微秒逆插入的已知行 + 旧档行：精确键排序且页链覆盖全部记录。

        镜像协调者 20:04 混合边界回放：微秒精度不得坍缩到秒（同秒逆插入
        按真实瞬时排序）；known→旧档续页必须继续推进到全部记录；旧偏移
        调用方保持原生 created_at 排序。
        """
        first = self._save_at(
            "2026-12-17T02:00:00.900000+00:00", "Asia/Shanghai", "r1-earlier-clock"
        )
        second = self._save_at(
            "2026-12-17T02:00:00.100000+00:00", "Asia/Shanghai", "r1-later-clock"
        )
        self.assertEqual((first, second), (1, 2))
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute(
                "INSERT INTO analysis_history (id, query_id, code, report_type, created_at) "
                "VALUES (17, 'legacy-prior', '600519', 'simple', '2026-12-16 10:00:00')"
            )
            conn.execute(
                "INSERT INTO analysis_history (id, query_id, code, report_type, created_at) "
                "VALUES (18, 'legacy-late', '600519', 'simple', '2026-12-18 10:00:00')"
            )
            conn.commit()
        finally:
            conn.close()

        # 同秒异微秒逆插入：按真实瞬时排序（.900 在前），id 决胜只作用于同键。
        same_day = self.client.get(
            "/api/v1/history",
            params={"normal_only": "true", "report_day": "2026-12-17"},
        ).json()
        self.assertEqual([item["id"] for item in same_day["items"]], [first, second])

        # 页尺寸 1 的游标推进覆盖全部四条（known→旧档继续推进，不丢档案）。
        seen: List[int] = []
        cursor = None
        for _ in range(8):
            params: dict = {"normal_only": "true", "limit": 1}
            if cursor:
                params["cursor"] = cursor
            payload = self.client.get("/api/v1/history", params=params).json()
            seen.extend(item["id"] for item in payload["items"])
            cursor = payload["next_cursor"]
            if not cursor:
                break
        self.assertEqual(sorted(seen), [1, 2, 17, 18])
        self.assertEqual(len(seen), 4)
        self.assertIsNone(cursor)

        # 旧偏移调用方保持原生 created_at 排序（不受快照键影响）。
        offsets = self.client.get(
            "/api/v1/history", params={"page": 1, "limit": 5}
        ).json()
        self.assertEqual(
            [item["id"] for item in offsets["items"]],
            [18, first, second, 17],
        )

    def test_legacy_partial_fraction_cursor_reaches_final_page(self) -> None:
        """旧库部分小数（.10/.01/裸秒）：分数不被截断错值，页链到末页。

        镜像协调者 legacy-fraction 回放：'.10' 排在 '.01' 前（100000µs vs
        10000µs），裸秒为 0；游标投影与 SQL 键同式，不再逐页重复。
        """
        conn = sqlite3.connect(self._db_path)
        try:
            for row_id, created in (
                (1, "2026-12-01 10:00:00.10"),
                (2, "2026-12-01 10:00:00.01"),
                (3, "2026-12-01 10:00:00"),
            ):
                conn.execute(
                    "INSERT INTO analysis_history "
                    "(id, query_id, code, report_type, created_at) "
                    "VALUES (?, 'legacy-frac', '600519', 'simple', ?)",
                    (row_id, created),
                )
            conn.commit()
        finally:
            conn.close()

        seen: List[int] = []
        cursor = None
        for _ in range(8):
            params: dict = {"normal_only": "true", "limit": 1}
            if cursor:
                params["cursor"] = cursor
            payload = self.client.get("/api/v1/history", params=params).json()
            seen.extend(item["id"] for item in payload["items"])
            cursor = payload["next_cursor"]
            if not cursor:
                break
        self.assertEqual(seen, [1, 2, 3])
        self.assertIsNone(cursor)


@unittest.skipIf(TestClient is None, "FastAPI TestClient 不可用")
class HomeDayFilterApiTestCase(unittest.TestCase):
    """首页日筛按上海报告日归档，宿主时区无关；旧记录按原 naive 日期回退。"""

    BEFORE_CUTOFF = "2026-12-15T15:59:59+00:00"  # 上海 23:59:59，洛杉矶 07:59:59
    AT_CUTOFF = "2026-12-15T16:00:00+00:00"  # 上海午夜日界，洛杉矶 08:00:00

    def setUp(self) -> None:
        assert TestClient is not None and create_app is not None
        auth._auth_enabled = False
        self._temp_dir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._temp_dir.name, "day-filter.db")
        os.environ["DATABASE_PATH"] = self._db_path
        Config._instance = None
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        static_dir = Path(self._temp_dir.name) / "empty-static"
        static_dir.mkdir(exist_ok=True)
        self.client = TestClient(create_app(static_dir=static_dir))
        self._original_tz = os.environ.get("TZ")

    def tearDown(self) -> None:
        if hasattr(self.client, "close"):
            self.client.close()
        DatabaseManager.reset_instance()
        self._temp_dir.cleanup()
        self._restore_tz()

    def _restore_tz(self) -> None:
        import time as time_module

        if self._original_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._original_tz
        if hasattr(time_module, "tzset"):
            time_module.tzset()

    def _use_host_timezone(self, name: str) -> None:
        import time as time_module

        os.environ["TZ"] = name
        if hasattr(time_module, "tzset"):
            time_module.tzset()

    def _seed_three_reports(self) -> dict[str, int]:
        ids = {
            "before-cutoff": self._save_at(
                self.BEFORE_CUTOFF, "600519", "贵州茅台", "day-before-cutoff"
            ),
            "at-cutoff": self._save_at(
                self.AT_CUTOFF, "000001", "平安银行", "day-at-cutoff"
            ),
            "same-time": self._save_at(
                self.AT_CUTOFF, "600031", "三一重工", "day-same-time"
            ),
        }
        return ids

    def _save_at(self, iso_instant: str, code: str, name: str, query_id: str) -> int:
        from datetime import datetime, timezone as datetime_timezone
        from unittest.mock import patch

        instant = datetime.fromisoformat(iso_instant)

        class FrozenDateTime(datetime):
            @classmethod
            def now(cls, tz=None):  # type: ignore[override]
                zoned = instant.astimezone(tz)
                return zoned if tz is not None else zoned.replace(tzinfo=None)

            @classmethod
            def utcnow(cls) -> datetime:  # type: ignore[override]
                return instant.astimezone(datetime_timezone.utc).replace(
                    tzinfo=None
                )

        with patch("src.storage.datetime", FrozenDateTime):
            return _save_report(self.db, code=code, name=name, query_id=query_id)

    def test_shanghai_day_boundary_is_host_independent(self) -> None:
        """同一 UTC 瞬时在 上海/洛杉矶 宿主下归入同一上海报告日。"""
        for host_tz, naive_created in (
            ("Asia/Shanghai", "2026-12-15 23:59:59"),
            ("America/Los_Angeles", "2026-12-15 07:59:59"),
        ):
            with self.subTest(host_tz=host_tz):
                DatabaseManager.reset_instance()
                self._temp_dir.cleanup()
                self._temp_dir = tempfile.TemporaryDirectory()
                self._db_path = os.path.join(self._temp_dir.name, "day-host.db")
                os.environ["DATABASE_PATH"] = self._db_path
                Config._instance = None
                self._use_host_timezone(host_tz)
                self.db = DatabaseManager.get_instance()

                ids = self._seed_three_reports()

                with self.db.get_session() as session:
                    before = session.get(AnalysisHistory, ids["before-cutoff"])
                    at = session.get(AnalysisHistory, ids["at-cutoff"])
                    assert before is not None and at is not None
                    # 时区可证锚点：UTC naive 与宿主无关；created_at 保持宿主口径。
                    self.assertEqual(
                        before.created_at_utc.strftime("%Y-%m-%d %H:%M:%S"),
                        "2026-12-15 15:59:59",
                    )
                    self.assertEqual(
                        at.created_at_utc.strftime("%Y-%m-%d %H:%M:%S"),
                        "2026-12-15 16:00:00",
                    )
                    self.assertEqual(
                        before.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                        naive_created,
                    )
                    # 上海日界：16:00:00Z 前后分属两个上海日，与宿主无关。
                    self.assertEqual(
                        before.report_day.strftime("%Y-%m-%d"), "2026-12-15"
                    )
                    self.assertEqual(
                        at.report_day.strftime("%Y-%m-%d"), "2026-12-16"
                    )

    def test_same_instant_records_order_by_stable_identity(self) -> None:
        """相同生成时刻按稳定报告身份排序（新写入靠前）。"""
        ids = self._seed_three_reports()
        _, total = self.db.get_analysis_history_paginated(limit=10)
        self.assertEqual(total, 3)
        page_ids, _ = self.db.get_analysis_history_paginated(limit=10)
        self.assertEqual(
            [row.id for row in page_ids],
            [ids["same-time"], ids["at-cutoff"], ids["before-cutoff"]],
        )

    def test_day_filter_partitions_by_shanghai_day_via_api(self) -> None:
        """normal_only + report_day 经公开 API 按上海日分区。"""
        ids = self._seed_three_reports()

        day_15 = self.client.get(
            "/api/v1/history",
            params={"normal_only": "true", "report_day": "2026-12-15"},
        )
        self.assertEqual(day_15.status_code, 200)
        payload = day_15.json()
        self.assertEqual(
            [item["id"] for item in payload["items"]], [ids["before-cutoff"]]
        )
        self.assertEqual(payload["items"][0]["report_day"], "2026-12-15")
        # 列表项附加时区可证 UTC 锚点，供前端按 Asia/Shanghai 渲染卡片时间。
        self.assertEqual(
            payload["items"][0]["created_at_utc"], "2026-12-15T15:59:59"
        )

        day_16 = self.client.get(
            "/api/v1/history",
            params={"normal_only": "true", "report_day": "2026-12-16"},
        )
        self.assertEqual(day_16.status_code, 200)
        self.assertEqual(
            [item["id"] for item in day_16.json()["items"]],
            [ids["same-time"], ids["at-cutoff"]],
        )

    def test_day_filter_is_host_independent_via_api(self) -> None:
        """洛杉矶宿主上同一组瞬时得到同样的日筛分区。"""
        self._use_host_timezone("America/Los_Angeles")
        ids = self._seed_three_reports()
        day_15 = self.client.get(
            "/api/v1/history",
            params={"normal_only": "true", "report_day": "2026-12-15"},
        ).json()
        self.assertEqual(
            [item["id"] for item in day_15["items"]], [ids["before-cutoff"]]
        )
        day_16 = self.client.get(
            "/api/v1/history",
            params={"normal_only": "true", "report_day": "2026-12-16"},
        ).json()
        self.assertEqual(
            [item["id"] for item in day_16["items"]],
            [ids["same-time"], ids["at-cutoff"]],
        )

    def test_day_filter_falls_back_to_legacy_naive_date(self) -> None:
        """旧 naive 记录按原 naive 日期参与日筛且时区未知，不被主机改天。"""
        ids = self._seed_three_reports()
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute(
                "INSERT INTO analysis_history "
                "(id, query_id, code, report_type, created_at) "
                "VALUES (10, 'legacy-naive', '600030', 'simple', "
                "'2026-12-14 01:00:00')"
            )
            conn.commit()
        finally:
            conn.close()

        # 即使当前宿主是上海时区，旧记录也按其原 naive 日期 12-14 命中日筛。
        legacy_day = self.client.get(
            "/api/v1/history",
            params={"normal_only": "true", "report_day": "2026-12-14"},
        ).json()
        self.assertEqual([item["id"] for item in legacy_day["items"]], [10])
        self.assertIsNone(legacy_day["items"][0]["report_day"])

        all_days = self.client.get(
            "/api/v1/history", params={"normal_only": "true"}
        ).json()
        self.assertEqual(
            [item["id"] for item in all_days["items"]],
            [ids["same-time"], ids["at-cutoff"], ids["before-cutoff"], 10],
        )

    def test_normal_only_excludes_market_review(self) -> None:
        """normal_only 只取普通个股报告；缺省调用保持旧的全量行为。"""
        ids = self._seed_three_reports()
        conn = sqlite3.connect(self._db_path)
        try:
            conn.execute(
                "INSERT INTO analysis_history "
                "(id, query_id, code, name, report_type, created_at) "
                "VALUES (20, 'mr-1', 'MARKET', '大盘复盘', 'market_review', "
                "'2026-12-15 20:00:00')"
            )
            conn.commit()
        finally:
            conn.close()

        normal = self.client.get(
            "/api/v1/history", params={"normal_only": "true"}
        ).json()
        self.assertNotIn(20, [item["id"] for item in normal["items"]])

        legacy_default = self.client.get("/api/v1/history").json()
        self.assertIn(20, [item["id"] for item in legacy_default["items"]])
        self.assertIn(ids["before-cutoff"], [i["id"] for i in legacy_default["items"]])


@unittest.skipIf(TestClient is None, "FastAPI TestClient 不可用")
class HomeSnapshotPaginationApiTestCase(unittest.TestCase):
    """首页快照分页：翻页期间的写入与删除按同一快照处理。"""

    def setUp(self) -> None:
        assert TestClient is not None and create_app is not None
        auth._auth_enabled = False
        self._temp_dir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._temp_dir.name, "snapshot.db")
        os.environ["DATABASE_PATH"] = self._db_path
        Config._instance = None
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        static_dir = Path(self._temp_dir.name) / "empty-static"
        static_dir.mkdir(exist_ok=True)
        self.client = TestClient(create_app(static_dir=static_dir))

    def tearDown(self) -> None:
        if hasattr(self.client, "close"):
            self.client.close()
        DatabaseManager.reset_instance()
        self._temp_dir.cleanup()

    def _seed_five_reports(self) -> List[int]:
        from datetime import datetime, timedelta as td
        from unittest.mock import patch

        ids: List[int] = []
        base = datetime(2026, 12, 15, 10, 0, 0)
        for index in range(5):
            instant = base + td(minutes=index)
            code = f"60051{index}"

            class FrozenDateTime(datetime):
                @classmethod
                def now(cls, tz=None):  # type: ignore[override]
                    zoned = instant.astimezone(tz)
                    return zoned if tz is not None else zoned.replace(tzinfo=None)

            with patch("src.storage.datetime", FrozenDateTime):
                ids.append(
                    _save_report(
                        self.db,
                        code=code,
                        name=f"股票{index}",
                        query_id=f"snapshot-{index}",
                    )
                )
        return ids

    def _page1(self, limit: int = 2) -> dict:
        response = self.client.get(
            "/api/v1/history",
            params={"normal_only": "true", "limit": limit},
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_watermark_excludes_new_reports_from_paging_chain(self) -> None:
        """翻页期间生成的新报告不混入未完成的旧页链。"""
        ids = self._seed_five_reports()
        page1 = self._page1()
        self.assertEqual([item["id"] for item in page1["items"]], ids[4:2:-1])
        self.assertEqual(page1["total"], 5)
        self.assertEqual(page1["watermark"], max(ids))
        cursor = page1["next_cursor"]
        self.assertIsNotNone(cursor)

        # 翻页前的并发写入：一份新的普通报告 + 一份市场复盘。
        new_report = self._save_at_now(
            "000001", "平安银行", "snapshot-new-during-paging"
        )
        self.assertGreater(new_report, max(ids))

        page2 = self.client.get(
            "/api/v1/history",
            params={
                "normal_only": "true",
                "limit": 2,
                "cursor": cursor,
            },
        ).json()
        self.assertEqual([item["id"] for item in page2["items"]], ids[2:0:-1])
        self.assertEqual(page2["total"], 5, "总数固定在快照水位内")
        self.assertFalse(page2["snapshot_expired"])

    def _save_at_now(self, code: str, name: str, query_id: str) -> int:
        return _save_report(self.db, code=code, name=name, query_id=query_id)

    def test_cursor_continues_after_consumed_boundary_deleted(self) -> None:
        """已消费的边界行被删除后，游标凭边界值本身续页，不重复不漏读。"""
        ids = self._seed_five_reports()
        page1 = self._page1()
        boundary_id = page1["items"][-1]["id"]  # ids[3]

        self.assertEqual(
            self.db.delete_analysis_history_records([boundary_id]), 1
        )

        page2 = self.client.get(
            "/api/v1/history",
            params={
                "normal_only": "true",
                "limit": 2,
                "cursor": page1["next_cursor"],
            },
        ).json()
        self.assertEqual(
            [item["id"] for item in page2["items"]],
            [ids[2], ids[1]],
            "边界行已删仍须从其排序值之后续页",
        )
        self.assertEqual(page2["total"], 4)

    def test_expired_cursor_marks_snapshot_expired(self) -> None:
        """超过有效期的游标显式失效，客户端重开第一页。"""
        from src.services.history_service import (
            SNAPSHOT_CURSOR_TTL_SECONDS,
            _history_filter_fingerprint,
            encode_history_cursor,
        )

        self._seed_five_reports()
        page1 = self._page1()
        boundary = page1["items"][0]
        stale_cursor = encode_history_cursor(
            sort_us=1765799440_000000,
            record_id=boundary["id"],
            watermark=page1["watermark"],
            fingerprint=_history_filter_fingerprint(
                stock_code=None,
                report_type=None,
                normal_only=True,
                report_day=None,
                start_date=None,
                end_date=None,
            ),
            issued_at=time.time() - SNAPSHOT_CURSOR_TTL_SECONDS - 10,
        )
        response = self.client.get(
            "/api/v1/history",
            params={
                "normal_only": "true",
                "limit": 2,
                "cursor": stale_cursor,
            },
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["snapshot_expired"])
        self.assertEqual(payload["items"], [])
        self.assertIsNone(payload["next_cursor"])
        self.assertIsNone(payload["watermark"])

    def test_filter_drift_marks_snapshot_expired(self) -> None:
        """翻页链中改变筛选条件显式失效，不得跨快照混页。"""
        self._seed_five_reports()
        page1 = self._page1()
        drifted = self.client.get(
            "/api/v1/history",
            params={
                "normal_only": "true",
                "limit": 2,
                "cursor": page1["next_cursor"],
                "report_day": "2026-12-15",
            },
        ).json()
        self.assertTrue(drifted["snapshot_expired"])
        self.assertEqual(drifted["items"], [])

    def test_invalid_report_day_returns_422(self) -> None:
        """report_day 由 API 层 Pydantic date 严格校验（非法 422，R1 契约）；游标仍 400。"""
        self._seed_five_reports()
        response = self.client.get(
            "/api/v1/history",
            params={"normal_only": "true", "report_day": "not-a-date"},
        )
        self.assertEqual(response.status_code, 422)

        malformed_cursor = self.client.get(
            "/api/v1/history",
            params={"normal_only": "true", "cursor": "not-a-cursor"},
        )
        self.assertEqual(malformed_cursor.status_code, 400)
        self.assertEqual(malformed_cursor.json()["error"], "invalid_request")

    def test_malformed_cursor_returns_400(self) -> None:
        """畸形游标按 400 拒绝，不静默当第一页。"""
        self._seed_five_reports()
        response = self.client.get(
            "/api/v1/history",
            params={"normal_only": "true", "cursor": "not-a-cursor"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "invalid_request")

    def test_cursor_protocol_tampering_returns_400_not_500(self) -> None:
        """复审返修：游标协议损坏一律 400，不进入 SQL 绑定误报 500。

        覆盖公共契约反例：越界 SQLite 有符号 64 位整数（此前绑定
        OverflowError 误报 500）、宽松解码可接受的非规范 Base64、
        非整数/非规范签发时刻字段；规范下发游标续页链保持可用。
        """
        import base64 as b64
        from src.services.history_service import decode_history_cursor

        self._seed_five_reports()
        page1 = self._page1()
        self.assertTrue(page1["next_cursor"])
        valid_cursor = page1["next_cursor"]

        def tamper_field(token: str, field_index: int, value: str) -> str:
            raw = b64.urlsafe_b64decode(token.encode("ascii")).decode("utf-8")
            parts = raw.split("|")
            parts[field_index] = value
            return b64.urlsafe_b64encode(
                "|".join(parts).encode("utf-8")
            ).decode("ascii")

        def expect_400(token: str) -> None:
            response = self.client.get(
                "/api/v1/history",
                params={"normal_only": "true", "cursor": token},
            )
            self.assertEqual(response.status_code, 400, token)
            self.assertEqual(response.json()["error"], "invalid_request")

        # record_id/watermark 超出 SQLite 有符号 64 位绑定范围
        expect_400(tamper_field(valid_cursor, 2, str(2**63)))
        expect_400(tamper_field(valid_cursor, 3, str(2**64 + 5)))
        # 规范超大签发时刻：TTL 减法转 float 会 OverflowError，须在解码层拒绝
        expect_400(tamper_field(valid_cursor, 5, str(10**309)))
        # 负值与规范化后不一致的字段形状（浮点/前导零/加号）
        expect_400(tamper_field(valid_cursor, 2, "-1"))
        expect_400(tamper_field(valid_cursor, 5, "1.5"))
        expect_400(tamper_field(valid_cursor, 5, "01"))
        expect_400(tamper_field(valid_cursor, 5, "+1"))
        # 非规范编码：宽松解码器接受的多余填充位，解码结果与原 token
        # 相同，但规范重编码不一致仍拒收
        non_canonical = valid_cursor + "=="
        self.assertEqual(
            b64.urlsafe_b64decode(non_canonical.encode("ascii")),
            b64.urlsafe_b64decode(valid_cursor.encode("ascii")),
        )
        expect_400(non_canonical)

        # 规范签发游标解码为整数字段；续页链在严格解码下保持可用
        decoded = decode_history_cursor(valid_cursor)
        self.assertIsInstance(decoded["issued_at"], int)
        self.assertIsInstance(decoded["record_id"], int)
        page2 = self.client.get(
            "/api/v1/history",
            params={
                "normal_only": "true",
                "limit": 2,
                "cursor": valid_cursor,
            },
        )
        self.assertEqual(page2.status_code, 200)
        self.assertFalse(page2.json()["snapshot_expired"])
        self.assertTrue(page2.json()["items"])

    def test_legacy_offset_callers_keep_old_contract(self) -> None:
        """旧 page/limit 偏移分页（大盘等）行为不变；快照字段仅 normal_only 路径。"""
        from datetime import datetime as dt
        from unittest.mock import patch

        self._seed_five_reports()
        instant = dt(2026, 12, 15, 20, 0, 0)

        class FrozenDateTime(dt):
            @classmethod
            def now(cls, tz=None):  # type: ignore[override]
                zoned = instant.astimezone(tz)
                return zoned if tz is not None else zoned.replace(tzinfo=None)

        with patch("src.storage.datetime", FrozenDateTime):
            conn = sqlite3.connect(self._db_path)
            try:
                conn.execute(
                    "INSERT INTO analysis_history "
                    "(id, query_id, code, name, report_type, created_at) "
                    "VALUES (30, 'mr-snap', 'MARKET', '大盘复盘', 'market_review', "
                    "'2026-12-15 20:00:00')"
                )
                conn.commit()
            finally:
                conn.close()

        market_page = self.client.get(
            "/api/v1/history",
            params={"report_type": "market_review", "page": 1, "limit": 10},
        ).json()
        self.assertEqual(
            [item["id"] for item in market_page["items"]], [30]
        )
        self.assertEqual(market_page["total"], 1)
        self.assertFalse(market_page["snapshot_expired"])
        self.assertIsNone(market_page["watermark"], "旧偏移调用方不做快照（R1 收敛）")
        self.assertIsNone(market_page["next_cursor"])

        # 旧偏移分页第 2 页仍按 offset 语义。
        page1 = self.client.get(
            "/api/v1/history", params={"page": 1, "limit": 2}
        ).json()
        page2 = self.client.get(
            "/api/v1/history", params={"page": 2, "limit": 2}
        ).json()
        ids_all = [item["id"] for item in page1["items"]] + [
            item["id"] for item in page2["items"]
        ]
        self.assertEqual(len(ids_all), 4)
        self.assertEqual(len(set(ids_all)), 4)


    def test_cursor_alone_is_self_contained_snapshot(self) -> None:
        """游标自包含水位：单独使用（不带任何水位参数）也锁定首快照。

        回填插入一份 created_at 早于已消费边界、但 id 更高的普通报告
        （如迁移/补录数据），续页不得把它混入未完成的页链。
        """
        ids = self._seed_five_reports()
        page1 = self._page1()
        boundary_id = page1["items"][-1]["id"]  # ids[3]
        boundary_created = page1["items"][-1]["created_at"]

        self.assertEqual(
            self.db.delete_analysis_history_records([boundary_id]), 1
        )

        from datetime import datetime as dt, timedelta as td
        from unittest.mock import patch

        # 回填行：created_at 早于边界（排序应落在续页范围内），id 更高。
        backdated = dt.fromisoformat(boundary_created) - td(minutes=30)

        class FrozenDateTime(dt):
            @classmethod
            def now(cls, tz=None):  # type: ignore[override]
                zoned = backdated.astimezone(tz)
                return zoned if tz is not None else zoned.replace(tzinfo=None)

        with patch("src.storage.datetime", FrozenDateTime):
            inserted = _save_report(
                self.db,
                code="600030",
                name="中信证券",
                query_id="snapshot-backdated",
            )
        self.assertGreater(inserted, boundary_id)

        page2 = self.client.get(
            "/api/v1/history",
            params={
                "normal_only": "true",
                "limit": 10,
                "cursor": page1["next_cursor"],
            },
        ).json()
        self.assertNotIn(
            inserted,
            [item["id"] for item in page2["items"]],
            "回填行不得突破首快照水位混入页链",
        )
        self.assertEqual(
            [item["id"] for item in page2["items"]], [ids[2], ids[1], ids[0]]
        )


    def test_snapshot_offset_applies_page_without_cursor(self) -> None:
        """R2：无游标时快照首页请求按 page 偏移取页（HTTP 文档语义）。"""
        ids = self._seed_five_reports()
        page1 = self.client.get(
            "/api/v1/history",
            params={"normal_only": "true", "page": 1, "limit": 2},
        ).json()
        self.assertEqual([item["id"] for item in page1["items"]], ids[4:2:-1])
        page2 = self.client.get(
            "/api/v1/history",
            params={"normal_only": "true", "page": 2, "limit": 2},
        ).json()
        self.assertEqual(page2["page"], 2)
        self.assertEqual(
            [item["id"] for item in page2["items"]],
            ids[2:0:-1],
            "无游标的 page=2 必须按偏移返回第二页",
        )
        # 水位/总数契约不变。
        self.assertEqual(page2["watermark"], max(ids))
        self.assertEqual(page2["total"], 5)


@unittest.skipIf(TestClient is None, "FastAPI TestClient 不可用")
class StableIdentityApiTestCase(unittest.TestCase):
    """公开 API 面上验证：旧数字链接删除后 404 且生成新报告后仍 404。"""

    def setUp(self) -> None:
        assert TestClient is not None and create_app is not None
        auth._auth_enabled = False
        self._temp_dir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._temp_dir.name, "identity-api.db")
        os.environ["DATABASE_PATH"] = self._db_path
        Config._instance = None
        DatabaseManager.reset_instance()
        self.db = DatabaseManager.get_instance()
        static_dir = Path(self._temp_dir.name) / "empty-static"
        static_dir.mkdir(exist_ok=True)
        self.client = TestClient(create_app(static_dir=static_dir))

    def tearDown(self) -> None:
        # 仓库 conftest 的 _ThreadlessTestClient 不提供 close()。
        if hasattr(self.client, "close"):
            self.client.close()
        DatabaseManager.reset_instance()
        self._temp_dir.cleanup()

    def test_old_numeric_link_stays_404_after_new_generation(self) -> None:
        """稳定链接不得静默恢复为另一份报告或指向被复用的行。"""
        survivor = self._save("600519", "贵州茅台", "api-survivor")
        removed = self._save("000001", "平安银行", "api-removed")
        self.assertGreater(removed, survivor)
        self.assertEqual(
            self.client.get(f"/api/v1/history/{removed}").status_code, 200
        )

        response = self.client.request(
            "DELETE", "/api/v1/history", json={"record_ids": [removed]}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["deleted"], 1)
        self.assertEqual(
            self.client.get(f"/api/v1/history/{removed}").status_code, 404
        )

        fresh = self._save("600031", "三一重工", "api-after-delete")
        self.assertNotEqual(fresh, removed)
        old_link = self.client.get(f"/api/v1/history/{removed}")
        self.assertEqual(old_link.status_code, 404, "旧链接不得复用为新报告")
        survivor_link = self.client.get(f"/api/v1/history/{survivor}")
        self.assertEqual(survivor_link.status_code, 200)
        self.assertEqual(survivor_link.json()["meta"]["query_id"], "api-survivor")
        fresh_link = self.client.get(f"/api/v1/history/{fresh}")
        self.assertEqual(fresh_link.status_code, 200)
        self.assertEqual(fresh_link.json()["meta"]["query_id"], "api-after-delete")

    def _save(self, code: str, name: str, query_id: str) -> int:
        return _save_report(self.db, code=code, name=name, query_id=query_id)
